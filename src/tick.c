/* tick.c - Adaptive Tick Scheduler, Physics Sleep & Exact Node-Matrix Skip (#1415).
 * Included from occ.c after interp.c (uses ip_tag / ip_nodes / ip_seen / ip_rsq).
 *
 * Three unified layers (all backed by one CONTINUOUS USAGE_FLOOR MEM_LIFE_MAP contract
 * `tick_sched` in src/memory.c: 0 B in main menu, 16..32..136 KB in-map, zero raw allocs):
 *   1. Exact Scenery Node-Matrix & Inert-Object Skip (nmx_on, obi_on): bit-exact skip of
 *      non-animated scenery 0x8DDF0 / 0x8FB70 when inputs & bounds checksum are unchanged.
 *   2. Static Always-On Optimizations (active even when gov_tl_lv == 0 / gov_ai_lv == 0;
 *      sim-mutating sleep & AI perception skip locked out in MP/System Link #289):
 *      (a) Frustum-offscreen or Hi-Z-occluded entities drop to 15 Hz (stride 2), strictly
 *          phase-staggered by attachment group root `(root_idx ^ tick) & 1`.
 *      (b) Automatic physics sleep for quiescent unattached rigid bodies (unoccupied vehicles,
 *          weapons, equipment, crates/debris) after 15 settled ticks, with deterministic 0-tick
 *          wake on damage, collision/impulse, player proximity (< 12 wu), or explicit wake.
 *   3. Governor v2 Visible Screen-Size Scheduling (gov_tl_lv / gov_ai_lv, 0..4):
 *      Progressive solid-angle^2 (r^2 / (d^2 * fov_scale^2)) classes drop visible animation,
 *      attachments & AI perception smallest-first (30 -> 15 -> 10 Hz), phase-staggered and
 *      feeding stride-aware Interpolation v2 (src/interp.c) for smooth 60 FPS motion. */
#include "tick_sched.c"

#define NMX_N         TKS_MAX_OBJ
#define TK_HIZ_N      256u
#define TK_MIN_BYTES  (16u << 10)
#define TK_TGT_BYTES  (32u << 10)
#define TK_MAX_BYTES  (136u << 10)
#define NMX_GR        __attribute__((target("general-regs-only")))

struct tick_hiz_e { u32 datum, frame; };
struct tick_hdr_s { struct tick_hiz_e hiz[TK_HIZ_N]; };
_Static_assert(sizeof(struct tick_hdr_s) == 2048u, "tick_hdr_s layout");

struct tick_slot_s {
    u32         nmx_h, nmx_f1, nmx_f2, nmx_ck; /* 16 B: exact scenery input hash + bounds tripwire */
    u32         nmx_fck;                        /*  4 B: verify-mode full output checksum */
    u32         tkd_h, tkd_rh;                  /*  8 B: pose/sleep handle + group root handle */
    float       tkd_p[3];                       /* 12 B: root world position at last update/check */
    u32         tkd_gt;                         /*  4 B: group class cache tick */
    u16         tkd_gsalt;                      /*  2 B: group root handle salt (rh >> 16) */
    u8          nmx_nn;                         /*  1 B: exact-skip model node count */
    u8          tkd_n;                          /*  1 B: pose-skip model node count */
    tks_entry_t tks;                            /* 16 B: #1415 scheduler + physics sleep + stride */
};
_Static_assert(sizeof(struct tick_slot_s) == 64u, "tick_slot_s layout");

MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, TK_MIN_BYTES, TK_TGT_BYTES,
                 TK_MAX_BYTES, 0u, MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR,
                 sizeof(struct tick_hdr_s), PQ_OBJ);

static mem_handle_t        g_tick_h;
static struct tick_hdr_s  *g_tick_hdr;
static struct tick_slot_s *g_tick_sl;
static u32                 g_tick_cap;
static u32                 g_tick_red_tick = 0xFFFFFFFFu;
static u32                 g_tick_red_cnt;
static u8                  g_tick_alloc_fail;

#define tkd_div tks_div

u32 nmx_on = 2u;
u32 nmx_calls, nmx_elig, nmx_skip, nmx_ver, nmx_bad, nmx_pend, nmx_extc, nmx_ext;
static u32 nmx_vf;

u32 gov_tl_lv;
u32 tkd_full[6], tkd_skips, tkd_moves;
u32 tks_sleep_skips, tks_off_skips, tks_gov_skips;
static u32 tkd_cur = 5u;
static const u8 *tkd_rt;
static u32 tkd_rth;

static inline u32 tkd_tick(void)
{
    u32 g = *(const u32 *)0x2F8CA0;
    return g ? *(const u32 *)(g + 0xC) : 0u;
}

/* #289 System Link / Multiplayer lockout: STK_MAP_TYPE==1 (MP map) or [0x2FABF0]>=2 (client/host). */
static inline u8 tick_mp_lock(void)
{
    return (u8)((*(volatile const u16 *)STK_MAP_TYPE == 1u) ||
                (*(volatile const u32 *)0x2FABF0u >= 2u));
}

static void tick_rebind(void *base, uint32_t granted, void *ctx)
{
    u32 old_cap = g_tick_cap, cap;
    (void)ctx;
    if (!base || granted <= sizeof(struct tick_hdr_s)) {
        g_tick_hdr = 0; g_tick_sl = 0; g_tick_cap = 0u;
        return;
    }
    cap = (granted - (u32)sizeof(struct tick_hdr_s)) / (u32)sizeof(struct tick_slot_s);
    if (cap > NMX_N) cap = NMX_N;
    if (!g_tick_hdr) {
        memset(base, 0, sizeof(struct tick_hdr_s) + cap * sizeof(struct tick_slot_s));
    } else if (cap > old_cap) {
        struct tick_slot_s *sl = (struct tick_slot_s *)((u8 *)base + sizeof(struct tick_hdr_s));
        memset(sl + old_cap, 0, (cap - old_cap) * sizeof(struct tick_slot_s));
    }
    g_tick_hdr = (struct tick_hdr_s *)base;
    g_tick_sl  = (struct tick_slot_s *)((u8 *)base + sizeof(struct tick_hdr_s));
    g_tick_cap = cap;
}

static int tick_ensure(u32 arr, u32 idx_need)
{
    u32 live_slots = idx_need + 1u;
    if (arr) {
        u32 hwm = *(const u16 *)(arr + 0x2E);
        if (hwm > live_slots) live_slots = hwm;
    }
    if (live_slots > NMX_N) live_slots = NMX_N;
    if (g_tick_sl && live_slots <= g_tick_cap) return 1;
    if (g_tick_alloc_fail) return g_tick_sl != 0;
    if (!g_tick_h.id) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { 0xC115u, 64u, TK_MIN_BYTES, TK_TGT_BYTES, TK_MAX_BYTES,
                         (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR),
                         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0u },
                .step_bytes = 0u, .profile = (u8)MEM_PROFILE_CONTINUOUS,
                .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0u
            },
            .fixed_hdr_bytes = sizeof(struct tick_hdr_s),
            .elem_bytes = sizeof(struct tick_slot_s),
            .grow_quantum = 4096u, .disk_max_bytes = 0u,
            .on_rebind = tick_rebind, .ctx = 0,
            .client_id = 0xC115u, .pf_stage = PQ_OBJ,
            .domain = GOV_DOM_CPU_CACHE, .base_prio = MEM_PRIO_DEFAULT
        };
        if (mem_bind_client(&g_tick_h, &d) > (u32)MEM_ST_DEGRADED) {
            g_tick_alloc_fail = 1u;
            return 0;
        }
    }
    if (live_slots > g_tick_cap) (void)mem_need(&g_tick_h, live_slots);
    return g_tick_sl != 0 && idx_need < g_tick_cap;
}

void tick_map_teardown(void)
{
    if (g_tick_h.id) mem_release(&g_tick_h);
    g_tick_hdr = 0; g_tick_sl = 0; g_tick_cap = 0u;
    g_tick_red_tick = 0xFFFFFFFFu; g_tick_red_cnt = 0u;
    g_tick_alloc_fail = 0u;
}

/* Called by src/occ_tests.c:occ_obj_rect(): stamp Hi-Z occlusion (1) or clear on visible (0). */
void tick_note_vis(u32 datum_va, u32 occluded)
{
    struct tick_hiz_e *he;
    if (!g_tick_hdr || !datum_va) return;
    he = &g_tick_hdr->hiz[(datum_va * 0x9E3779B1u) >> 24u];
    if (occluded) {
        he->datum = datum_va;
        he->frame = occ_frame_no;
    } else if (he->datum == datum_va) {
        he->datum = 0u;
    }
}

static inline u8 tick_is_hiz_occl(const u8 *o)
{
    const struct tick_hiz_e *he;
    u32 va = (u32)o;
    if (!g_tick_hdr) return 0u;
    he = &g_tick_hdr->hiz[(va * 0x9E3779B1u) >> 24u];
    return (u8)(he->datum == va && (occ_frame_no - he->frame) <= 2u);
}

void tick_mark_wake(u32 idx)
{
    if (!g_tick_sl || idx >= g_tick_cap) return;
    g_tick_sl[idx].tks.flags |= TKS_FL_WAKE_REQ;
    g_tick_sl[idx].tks.flags &= (u8)~TKS_FL_ASLEEP;
    g_tick_sl[idx].tks.sleep_cnt = 0u;
}

/* Interp v2 stride hooks (src/interp.c): 0 overhead when no objects are reduced. */
u32 tick_any_reduced(void)
{
    if (!g_tick_sl || !g_tick_red_cnt) return 0u;
    return (tkd_tick() - g_tick_red_tick) <= 2u;
}

u32 tick_will_step(u32 idx, u32 cur_tick)
{
    const tks_entry_t *e;
    if (!g_tick_sl || idx >= g_tick_cap) return 1u;
    e = &g_tick_sl[idx].tks;
    if (e->stride <= 1u) return 1u;
    return (u32)tks_phase_match((u32)e->root_idx, cur_tick, e->stride);
}

void tick_interp_params(u32 idx, u32 cur_tick, u8 *out_stride, u8 *out_ticks_since)
{
    const tks_entry_t *e;
    u16 dt;
    if (!g_tick_sl || idx >= g_tick_cap) {
        *out_stride = 1u; *out_ticks_since = 0u;
        return;
    }
    e = &g_tick_sl[idx].tks;
    if (e->stride <= 1u) {
        *out_stride = 1u; *out_ticks_since = 0u;
        return;
    }
    dt = (u16)((u16)cur_tick - e->last_step_tick);
    *out_stride = e->stride;
    *out_ticks_since = (dt >= e->stride) ? (u8)(e->stride - 1u) : (u8)dt;
}

NMX_GR static const u8 *nmx_obj(u32 handle, u32 *hdr_out)
{
    u32 arr = *(const u32 *)0x2FC6AC, hdr, max, i;
    const u8 *h;
    if (!arr) return 0;
    hdr = *(const u32 *)(arr + 0x34); max = *(const u16 *)(arr + 0x20); i = handle & 0xFFFFu;
    if (!hdr || i >= max || i >= NMX_N) return 0;
    h = (const u8 *)(hdr + i * 12u);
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

NMX_GR static u32 nmx_full(const u8 *o, u32 n)
{
    return nmx_sum((const u32 *)(o + *(const s16 *)(o + 0x1A2)), n * 13u,
                   nmx_sum((const u32 *)(o + 0x50), 4, 0x9E3779B9u));
}

NMX_GR static inline u32 nmx_cheap(const u8 *o)
{
    return nmx_sum((const u32 *)(o + 0x50), 4, 0x85EBCA6Bu) | 1u;
}

NMX_GR static int nmx_fp(const u8 *o, u32 hdr, u32 *f1, u32 *f2)
{
    static const u8 offs[14] = {
        1, 3, 4, 5, 9, 10, 11, 12, 13, 14,
        0x60 / 4, 0x7C / 4, 0x80 / 4, 0x84 / 4
    };
    const u32 *w = (const u32 *)o;
    u32 ph, pck = 0, i, a = 0x811C9DC5u, b = 0x9E3779B9u;
    if (w[0x7C / 4] != 0xFFFFFFFFu) return 0;
    ph = w[0xCC / 4];
    if (ph != 0xFFFFFFFFu) {
        const u8 *hh = (const u8 *)(hdr + (ph & 0xFFFFu) * 12u), *p;
        s32 off;
        if ((ph & 0xFFFFu) >= NMX_N || *(const u16 *)hh != (u16)(ph >> 16)) return 0;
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

static const u8 *tkg_obj(u32 h, u32 hdr, u32 max)
{
    const u8 *hh;
    if (h == 0xFFFFFFFFu || (h & 0xFFFFu) >= max || (h & 0xFFFFu) >= NMX_N) return 0;
    hh = (const u8 *)(hdr + (h & 0xFFFFu) * 12u);
    if (*(const u16 *)hh != (u16)(h >> 16)) return 0;
    return *(const u8 * const *)(hh + 8);
}

static inline int tkd_anim(const u8 *o)
{
    return o[0x64] <= 1u && *(const u32 *)(o + 0x7C) != 0xFFFFFFFFu;
}

/* Group root of object handle h (o): *rh = root handle; *ok = 0 if an ancestor is non-animated. */
static const u8 *tkg_root(u32 h, const u8 *o, u32 hdr, u32 max, u32 *rh, u32 *ok)
{
    u32 lvl, ph;
    const u8 *p;
    *ok = 1u;
    for (lvl = 0; lvl < 8u; lvl++) {
        ph = *(const u32 *)(o + 0xCC);
        if (ph == 0xFFFFFFFFu || !(p = tkg_obj(ph, hdr, max))) break;
        h = ph; o = p;
        if (!tkd_anim(o)) *ok = 0u;
    }
    *rh = h;
    return o;
}

/* Per-tick camera frustum cones + normalized FOV scale^2 for zoom-aware screen size. */
#define TKG_TMAX 11.43f
struct tkg_cam { float p[3], f[3], t2, rs, sh, fsq; u32 cone; };
static struct tkg_cam tkg_c[IP_NOBS];
static float tkg_lf[IP_NOBS][3], tkg_lp[IP_NOBS][3], tkg_th[IP_NOBS], tkg_mv[IP_NOBS];
static u32 tkg_have, tkg_ctick = 0xFFFFFFFFu, tkg_ncam;

static float tkg_tan(float x)
{
    float x2 = x * x;
    float sn = x * (1.0f - x2 / 6.0f * (1.0f - x2 / 20.0f * (1.0f - x2 / 42.0f * (1.0f - x2 / 72.0f))));
    float cs = 1.0f - x2 / 2.0f * (1.0f - x2 / 12.0f * (1.0f - x2 / 30.0f * (1.0f - x2 / 56.0f * (1.0f - x2 / 90.0f))));
    return cs > 0.0001f ? sn / cs : 10000.0f;
}

static float tkg_tadd(float a, float b)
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
        float f0 = ob[8], f1 = ob[9], f2 = ob[10], ff = f0 * f0 + f1 * f1 + f2 * f2, fov = ob[14], th0, t, th, mv;
        c->p[0] = ob[0]; c->p[1] = ob[1]; c->p[2] = ob[2];
        c->fsq = 1.0f;
        c->cone = ff > 0.5f && ff < 2.0f;
        if (!c->cone) { tkg_have &= ~(1u << i); continue; }
        { float r = ip_rsq(ff); f0 *= r; f1 *= r; f2 *= r; }
        c->f[0] = f0; c->f[1] = f1; c->f[2] = f2;
        th = 0.0f; mv = 0.0f;
        if (tkg_have & (1u << i)) {
            float d = f0 * tkg_lf[i][0] + f1 * tkg_lf[i][1] + f2 * tkg_lf[i][2];
            float x = f1 * tkg_lf[i][2] - f2 * tkg_lf[i][1], y = f2 * tkg_lf[i][0] - f0 * tkg_lf[i][2], z = f0 * tkg_lf[i][1] - f1 * tkg_lf[i][0];
            float cr = x * x + y * y + z * z, dx = c->p[0] - tkg_lp[i][0], dy = c->p[1] - tkg_lp[i][1], dz = c->p[2] - tkg_lp[i][2];
            float dd = dx * dx + dy * dy + dz * dz;
            th = d > 0.7f ? (cr > 1e-12f ? cr * ip_rsq(cr) : 0.0f) / d : 1.0f;
            if (th > 1.0f) th = 1.0f;
            mv = dd > 1e-12f ? dd * ip_rsq(dd) : 0.0f;
            if (!(mv < 4.0f)) mv = 4.0f;
        }
        tkg_th[i] = th > tkg_th[i] * 0.5f ? th : tkg_th[i] * 0.5f;
        tkg_mv[i] = mv > tkg_mv[i] * 0.5f ? mv : tkg_mv[i] * 0.5f;
        tkg_lf[i][0] = f0; tkg_lf[i][1] = f1; tkg_lf[i][2] = f2;
        tkg_lp[i][0] = c->p[0]; tkg_lp[i][1] = c->p[1]; tkg_lp[i][2] = c->p[2];
        tkg_have |= 1u << i;
        if (!(fov > 0.01f && fov < 3.2f)) fov = 1.2217f;
        fov *= 0.5f; if (fov > 1.5f) fov = 1.5f;
        th0 = tkg_tan(fov);
        c->fsq = th0 * th0 * 2.04f;                /* normalized to 1.0 at standard 70 deg FOV */
        t = 1.30f * th0;                           /* drawn diagonal half-angle (16:9) */
        t = tkg_tadd(t, 0.2679f);                  /* + 15 deg margin */
        th = tkg_th[i];
        t = tkg_tadd(t, th < 0.9f ? 2.0f * th / (1.0f - th * th) : TKG_TMAX);
        c->t2 = t * t;
        c->rs = 1.0f / t;
        c->rs = (1.0f + c->t2) > 0.0f ? (1.0f + c->t2) * ip_rsq(1.0f + c->t2) * c->rs : 1.0f;
        c->sh = 2.0f * tkg_mv[i];
    }
}

static inline int tkg_drawn(const u8 *o)
{
    u32 h;
    if (!ip_seen) return 0;
    h = ((u32)o * 0x9E3779B1u) >> (32 - IP_SEEN_BITS);
    return ip_seen[2 * h] == (u32)o && ip_frame - ip_seen[2 * h + 1] <= 2u;
}

static float tkg_min_cam_dist_sq(const float *q)
{
    u32 i;
    float best = 1e30f;
    for (i = 0; i < tkg_ncam; i++) {
        const struct tkg_cam *k = &tkg_c[i];
        float d0 = q[0] - k->p[0], d1 = q[1] - k->p[1], d2 = q[2] - k->p[2];
        float dd = d0 * d0 + d1 * d1 + d2 * d2;
        if (dd < best) best = dd;
    }
    return best;
}

/* Visibility + screen-size class of one member at world position q, bounding radius r. */
static u32 tkg_mclass(const u8 *o, const float *q, float r)
{
    u32 i, best = 0u, drawn = (u32)tkg_drawn(o), c;
    u8 occl = tick_is_hiz_occl(o);
    if (o[0x64] <= 1u && *(const u32 *)(o + 0x1C8) != 0xFFFFFFFFu) return TKS_CLS_FULL; /* player unit */
    for (i = 0; i < tkg_ncam; i++) {
        const struct tkg_cam *k = &tkg_c[i];
        float d0 = q[0] - k->p[0], d1 = q[1] - k->p[1], d2 = q[2] - k->p[2];
        float dd = d0 * d0 + d1 * d1 + d2 * d2;
        u32 vis = drawn;
        if (!vis && k->cone) {
            float cr = (r >= 0.0f && r <= 64.0f) ? r : 0.0f;
            float s = cr * k->rs + k->sh, z, pp;
            d0 += k->f[0] * s; d1 += k->f[1] * s; d2 += k->f[2] * s;
            z = d0 * k->f[0] + d1 * k->f[1] + d2 * k->f[2];
            pp = d0 * d0 + d1 * d1 + d2 * d2 - z * z;
            vis = z > 0.0f && pp <= k->t2 * z * z;
        }
        c = tks_screen_class(r, dd, k->fsq, (u8)vis, occl);
        if (c > best) { best = c; if (best >= TKS_CLS_FULL) return TKS_CLS_FULL; }
    }
    return best;
}

/* Attachment-group class (highest member class, cached once per tick at root slot). */
static u32 tkg_gclass(const u8 *rt, u32 rh, u32 hdr, u32 max)
{
    u32 tick = tkd_tick(), c, h, st[8], dep = 0, n = 0, ri = rh & (NMX_N - 1u);
    struct tick_slot_s *e;
    const u8 *o;
    if (!g_tick_sl || ri >= g_tick_cap) return TKS_CLS_FULL;
    e = &g_tick_sl[ri];
    if (e->tkd_gsalt == (u16)(rh >> 16) && e->tkd_gt == tick) return e->tks.cls;
    tkg_cams(tick);
    c = tkg_mclass(rt, (const float *)(rt + 0xC), ((const float *)rt)[0x5C / 4]);
    h = *(const u32 *)(rt + 0xC8);
    while (c < TKS_CLS_FULL) {
        if (h == 0xFFFFFFFFu) { if (!dep) break; h = st[--dep]; continue; }
        if (++n > 64u) break;
        if (!(o = tkg_obj(h, hdr, max))) { h = 0xFFFFFFFFu; continue; }
        { u32 m = tkg_mclass(o, (const float *)(o + 0x50), ((const float *)o)[0x5C / 4]); if (m > c) c = m; }
        h = *(const u32 *)(o + 0xC4);
        if (*(const u32 *)(o + 0xC8) != 0xFFFFFFFFu && dep < 8u) { st[dep++] = h; h = *(const u32 *)(o + 0xC8); }
    }
    e->tkd_gsalt = (u16)(rh >> 16);
    e->tkd_gt = tick;
    e->tks.cls = (u8)c;
    return c;
}

static u32 tkd_vclass(u32 h, const u8 *o, u32 hdr, u32 max, u32 *rh, const u8 **rt, u32 *ok)
{
    u32 arr = *(const u32 *)0x2FC6AC;
    *rt = tkg_root(h, o, hdr, max, rh, ok);
    if (!tick_ensure(arr, (*rh) & (NMX_N - 1u))) return TKS_CLS_FULL;
    return tkg_gclass(*rt, *rh, hdr, max);
}

/* 1 = this tick's pose update skipped (stored pose translated along with group root).
 * Static offscreen/Hi-Z occluded -> 15 Hz always-on; visible -> Governor v2 gov_tl_lv. */
static u32 tkd_pre(u32 handle, const u8 *o, u32 hdr)
{
    u32 arr = *(const u32 *)0x2FC6AC, i = handle & (NMX_N - 1u), c, dv, k, tick, rh, ok;
    struct tick_slot_s *t, *rs;
    const u8 *rt;
    const float *vr;
    float *m, d[3], r, vsq;
    u8 mp;
    tkd_cur = TKS_CLS_FULL; tkd_rt = 0;
    if (!tkd_anim(o) || !tick_ensure(arr, i)) return 0u;
    c = tkd_vclass(handle, o, hdr, *(const u16 *)(arr + 0x20), &rh, &rt, &ok);
    if (!ok) c = TKS_CLS_FULL;
    tkd_cur = c; tkd_rt = rt; tkd_rth = rh;
    t = &g_tick_sl[i];
    rs = &g_tick_sl[rh & (NMX_N - 1u)];
    t->tks.root_idx = (u16)(rh & (NMX_N - 1u));
    t->tks.cls = (u8)c;
    if (c >= TKS_CLS_FULL) {
        t->tkd_rh = 0xFFFFFFFFu; t->tks.stride = 1u;
        return 0u;
    }
    vr = (const float *)(rt + 0x18);
    vsq = vr[0] * vr[0] + vr[1] * vr[1] + vr[2] * vr[2];
    r = ((const float *)rt)[0x5C / 4];
    mp = tick_mp_lock();
    dv = tks_eval_stride(&rs->tks, (u8)c, (u8)gov_tl_lv, r, vsq, mp);
    t->tks.stride = (u8)dv;
    rs->tks.stride = (u8)dv;
    tick = tkd_tick();
    if (dv <= 1u) { t->tkd_rh = 0xFFFFFFFFu; return 0u; }
    if (g_tick_red_tick != tick) { g_tick_red_tick = tick; g_tick_red_cnt = 1u; }
    else g_tick_red_cnt++;
    if (t->tkd_h != handle || !t->tkd_n || t->tkd_rh != rh) {
        t->tks.last_step_tick = (u16)tick;
        return 0u;
    }
    if (tks_phase_match(rh & (NMX_N - 1u), tick, (u8)dv)) {
        t->tks.last_step_tick = (u16)tick;
        return 0u;
    }
    d[0] = ((const float *)rt)[3] - t->tkd_p[0];
    d[1] = ((const float *)rt)[4] - t->tkd_p[1];
    d[2] = ((const float *)rt)[5] - t->tkd_p[2];
    if (d[0] != 0.0f || d[1] != 0.0f || d[2] != 0.0f) {
        m = (float *)(o + *(const s16 *)(o + 0x1A2));
        for (k = 0; k < t->tkd_n; k++, m += 13) { m[10] += d[0]; m[11] += d[1]; m[12] += d[2]; }
        m = (float *)(o + 0x50); m[0] += d[0]; m[1] += d[1]; m[2] += d[2];
        t->tkd_p[0] = ((const float *)rt)[3]; t->tkd_p[1] = ((const float *)rt)[4]; t->tkd_p[2] = ((const float *)rt)[5];
        tkd_moves++;
    }
    tkd_skips++;
    if (c == TKS_CLS_OFFSCREEN) tks_off_skips++; else tks_gov_skips++;
    return 1u;
}

static void tkd_post(u32 handle, const u8 *o, u32 cyc)
{
    u32 i = handle & (NMX_N - 1u), c = tkd_cur, n, lv = gov_tl_lv > 4u ? 4u : gov_tl_lv;
    struct tick_slot_s *t;
    const u8 *rt = tkd_rt;
    tkd_cur = TKS_CLS_FULL; tkd_rt = 0;
    if (!g_tick_sl || i >= g_tick_cap || c >= TKS_CLS_FULL || !rt) return;
    tkd_full[c] += cyc * tks_div[lv][c];
    t = &g_tick_sl[i];
    if (t->tkd_h != handle) { n = nmx_nodes(o); t->tkd_n = (u8)(n > 255u ? 0u : n); t->tkd_h = handle; }
    t->tkd_rh = tkd_rth;
    t->tkd_p[0] = ((const float *)rt)[3]; t->tkd_p[1] = ((const float *)rt)[4]; t->tkd_p[2] = ((const float *)rt)[5];
    t->tks.last_step_tick = (u16)tkd_tick();
}

static u32 nmx_sk_h;
u32 nmx_pre(u32 handle)
{
    S291_SCOPE(S9_NMPRE);
    u32 arr = *(const u32 *)0x2FC6AC, hdr, i = handle & (NMX_N - 1u), def, f1, f2, n;
    const u8 *o;
    struct tick_slot_s *e;
#ifdef DETCTR
    u32 s291_mod_was = 0;
#endif
    nmx_vf = 0; nmx_pend = 0; tkd_cur = TKS_CLS_FULL; nmx_sk_h = 0;
    o = nmx_obj(handle, &hdr);
    if (!o) return 0u;
#ifdef DETCTR
    if (s291_on) {
        if (*(const u32 *)(o + 0x7C) == 0xFFFFFFFFu) s291_x[S9X_NOGRAPH]++;
        s291_mod_was = s291_mod[i]; s291_mod[i] = 1;
    }
#endif
    if (o[0x64] <= 1u && tkd_pre(handle, o, hdr)) return 1u;
    if (!nmx_on || tkd_cur < TKS_CLS_FULL || *(const u32 *)(o + 0x7C) != 0xFFFFFFFFu) return 0u;
    nmx_calls++;
    if (!tick_ensure(arr, i)) { nmx_on = 0; return 0u; }
    e = &g_tick_sl[i];
    __builtin_prefetch(e);
    __builtin_prefetch(o); __builtin_prefetch(o + 0x20); __builtin_prefetch(o + 0x40);
    __builtin_prefetch(o + 0x60); __builtin_prefetch(o + 0x80); __builtin_prefetch(o + 0xC0);
    if (!nmx_fp(o, hdr, &f1, &f2)) { e->nmx_h = 0u; return 0u; }
    if (e->nmx_h == handle && e->nmx_f1 == f1 && e->nmx_f2 == f2) {
        nmx_elig++;
        if (nmx_cheap(o) != e->nmx_ck) nmx_extc++;
        else if (nmx_on >= 2u) {
            nmx_skip++; nmx_sk_h = handle;
#ifdef DETCTR
            if (s291_on) { s291_x[S9X_NMSKIP]++; s291_mod[i] = s291_mod_was; }
#endif
            return 1u;
        } else {
            nmx_vf = 1u; nmx_ver++;
            if (nmx_full(o, e->nmx_nn) != e->nmx_fck) nmx_ext++;
        }
        nmx_pend = 1u;
        return 0u;
    }
    e->nmx_h = 0u;
    def = ip_tag(*(const u32 *)o);
    if (!def || *(const u32 *)(def + 0x44) != 0xFFFFFFFFu) return 0u;
    if (!(n = nmx_nodes(o))) return 0u;
    e->nmx_nn = (u8)n;
    nmx_elig++;
    e->nmx_f1 = f1; e->nmx_f2 = f2;
    nmx_pend = 1u;
    return 0u;
}

void nmx_post(u32 handle, u32 cyc)
{
    S291_SCOPE(S9_NMPOST);
    u32 hdr, ck, k = handle & (NMX_N - 1u);
    const u8 *o;
    struct tick_slot_s *e;
#ifdef DETCTR
    if (s291_on) { s291_n[S9_NMC]++; s291_c[S9_NMC] += cyc; }
#endif
    if (tkd_cur < TKS_CLS_FULL) {
        o = nmx_obj(handle, &hdr);
        if (o) tkd_post(handle, o, cyc); else tkd_cur = TKS_CLS_FULL;
        return;
    }
    if (!nmx_pend || !g_tick_sl || k >= g_tick_cap) return;
    nmx_pend = 0u;
    o = nmx_obj(handle, &hdr);
    if (!o) return;
    e = &g_tick_sl[k];
    ck = nmx_full(o, e->nmx_nn);
    if (nmx_vf && ck != e->nmx_fck) nmx_bad++;
    e->nmx_fck = ck;
    e->nmx_ck = nmx_cheap(o); e->nmx_h = handle;
    nmx_vf = 0u;
}

/* ---- AI PERCEPTION SCHEDULING (0x156770 @0x14E1D7 -> aip_wrap) ----
 * Static offscreen/Hi-Z occluded actors run at 15 Hz in SP even at gov_ai_lv == 0.
 * Visible actors drop smallest-screen-size-first under Governor v2 gov_ai_lv (0..4).
 * Locked out in MP / System Link (#289). */
u32 gov_ai_lv, aip_full[6], aip_skips;
static u32 aip_cur = TKS_CLS_FULL;

u32 aip_pre(u32 actor)
{
    u32 arr = *(const u32 *)0x2FA244, unit, hdr, i = actor & 0xFFFFu, dv, tick, c, rh, ok, lv;
    const u8 *a, *o, *rt;
    aip_cur = TKS_CLS_FULL;
    if (!arr || tick_mp_lock()) return 0u;
    a = (const u8 *)(*(const u32 *)(arr + 0x34) + i * 0x724u);
    unit = *(const u32 *)(a + 0x18);
    if (unit == 0xFFFFFFFFu || !(o = nmx_obj(unit, &hdr))) return 0u;
    c = tkd_vclass(unit, o, hdr, *(const u16 *)(*(const u32 *)0x2FC6AC + 0x20), &rh, &rt, &ok);
    aip_cur = c;
    if (c >= TKS_CLS_FULL) return 0u;
    lv = gov_ai_lv > 4u ? 4u : gov_ai_lv;
    dv = tks_div[lv][c];
    if (dv <= 1u) return 0u;
    tick = tkd_tick();
    if (tks_phase_match(rh & (NMX_N - 1u), tick, (u8)dv)) return 0u;
    aip_skips++;
    if (c == TKS_CLS_OFFSCREEN) tks_off_skips++; else tks_gov_skips++;
    aip_cur = TKS_CLS_FULL;
    return 1u;
}

void aip_post(u32 cyc)
{
    u32 c = aip_cur, lv = gov_ai_lv > 4u ? 4u : gov_ai_lv;
    aip_cur = TKS_CLS_FULL;
    if (c < TKS_CLS_FULL) aip_full[c] += cyc * tks_div[lv][c];
}

/* ---- OBJECT ATTACHMENTS SCHEDULING (0x8D760 @0x8FC46 -> att_wrap) ---- */
u32 att_full[6], att_skips, att_mov, att_static, att_ty[8];
static u32 att_cur = TKS_CLS_FULL;

u32 att_pre(u32 handle)
{
    u32 hdr, c, dv, tick, rh = handle, ok, lv;
    const u8 *o = nmx_obj(handle, &hdr), *rt;
    att_cur = TKS_CLS_FULL;
    if (handle == nmx_sk_h) att_static++;
    if (!o) return 0u;
    att_ty[o[0x64] & 7u]++;
    rt = o;
    c = (o[0x64] <= 6u) ? tkd_vclass(handle, o, hdr, *(const u16 *)(*(const u32 *)0x2FC6AC + 0x20), &rh, &rt, &ok) : TKS_CLS_FULL;
    att_cur = c;
    if (c >= TKS_CLS_FULL) return 0u;
    {
        const float *v = (const float *)(o + 0x18), *w = (const float *)(o + 0x3C);
        const float *vr = (const float *)(rt + 0x18), *wr = (const float *)(rt + 0x3C);
        u32 mv = v[0] * v[0] + v[1] * v[1] + v[2] * v[2] > 0.0025f ||
                 w[0] * w[0] + w[1] * w[1] + w[2] * w[2] > 0.0004f ||
                 vr[0] * vr[0] + vr[1] * vr[1] + vr[2] * vr[2] > 0.0025f ||
                 wr[0] * wr[0] + wr[1] * wr[1] + wr[2] * wr[2] > 0.0004f;
        att_mov += mv;
        if (mv && (c >= TKS_CLS_TINY || o[0x64] == 5u)) return 0u;
    }
    lv = gov_tl_lv > 4u ? 4u : gov_tl_lv;
    if (tick_mp_lock() && c == TKS_CLS_OFFSCREEN && lv == 0u) return 0u;
    dv = tks_div[lv][c];
    if (dv <= 1u) return 0u;
    tick = tkd_tick();
    if (tks_phase_match(rh & (NMX_N - 1u), tick, (u8)dv)) return 0u;
    att_skips++;
    att_cur = TKS_CLS_FULL;
    return 1u;
}

void att_post(u32 cyc)
{
    u32 c = att_cur, lv = gov_tl_lv > 4u ? 4u : gov_tl_lv;
    att_cur = TKS_CLS_FULL;
    if (c < TKS_CLS_FULL) att_full[c] += cyc * tks_div[lv][c];
}

/* ---- AUTOMATIC PHYSICS SLEEP + EXACT INERT OBJECT SKIP (0x8FB70 @0x90294 -> obi_wrap) ----
 * Exact scenery/placeholder/sound-scenery inert skip (obi_on) PLUS static always-on automatic
 * rigid-body physics sleep for quiescent unattached vehicles, weapons, equipment, crates/debris
 * (locked out in MP/System Link #289). Deterministic 0-tick wake on damage (hp/shield/flags),
 * collision/impulse (velocity/position), player proximity (< 12 wu), control input, or parent. */
u32 obi_on = 2u, obi_cand, obi_skip, obi_rej[12], obi_ver, obi_bad, obi_bad_off, obi_bad_ty;
static u32 obi_vb[0x1A8 / 4], obi_vn;
static const u32 *obi_vo;
#define OBI_REJ(k) do { obi_rej[k]++; return 0u; } while (0)

static u32 tick_phys_sleep_try(u32 handle, const u8 *o, u32 ty, u32 f)
{
    u32 arr = *(const u32 *)0x2FC6AC, i = handle & (NMX_N - 1u);
    struct tick_slot_s *sl;
    const float *pos, *vel, *ang;
    float dsq, vsq, asq;
    u32 hp_bits, sh_bits;
    u8 wake_ev, mp = tick_mp_lock();

    if (mp || (f & 0x10000u) || *(const u16 *)(o + 0x86)) return 0u;
    if (*(const u32 *)(o + 0xCC) != 0xFFFFFFFFu || *(const u32 *)(o + 0xC8) != 0xFFFFFFFFu) return 0u;
    if (ty == 1u) { /* unoccupied, uncontrolled vehicle only */
        const float *ctl = (const float *)(o + 0x228);
        if (*(const u32 *)(o + 0x1C8) != 0xFFFFFFFFu || *(const u32 *)(o + 0x1B8) != 0u ||
            ctl[0] != 0.0f || ctl[1] != 0.0f) return 0u;
    } else if (ty != 2u && ty != 3u && ty != 4u && ty != 6u) {
        return 0u;
    }
    if (!tick_ensure(arr, i)) return 0u;
    tkg_cams(tkd_tick());
    sl = &g_tick_sl[i];
    sl->tks.flags |= TKS_FL_RIGID;
    sl->tks.flags &= (u8)~TKS_FL_EXEMPT;
    sl->tks.root_idx = (u16)i;

    pos = (const float *)(o + 0x0C);
    vel = (const float *)(o + 0x18);
    ang = (const float *)(o + 0x3C);
    dsq = tkg_min_cam_dist_sq(pos);
    vsq = vel[0] * vel[0] + vel[1] * vel[1] + vel[2] * vel[2];
    asq = ang[0] * ang[0] + ang[1] * ang[1] + ang[2] * ang[2];
    hp_bits = *(const u32 *)(o + 0x88);
    sh_bits = *(const u32 *)(o + 0x8C);
    wake_ev = (u8)((sl->tkd_h != handle) ||
                   ((*(const u16 *)(o + 0xB6) & 0x3060u) != 0u) ||
                   (*(const u32 *)(o + 0xAC) != 0xFFFFFFFFu) ||
                   (*(const u32 *)(o + 0xB0) != 0xFFFFFFFFu) ||
                   (pos[0] != sl->tkd_p[0]) || (pos[1] != sl->tkd_p[1]) || (pos[2] != sl->tkd_p[2]));
    if (tks_sleep_step(&sl->tks, dsq, vsq, asq, hp_bits, sh_bits, wake_ev, mp)) {
        tks_sleep_skips++;
        return 1u;
    }
    sl->tkd_h = handle;
    sl->tkd_p[0] = pos[0]; sl->tkd_p[1] = pos[1]; sl->tkd_p[2] = pos[2];
    sl->tks.stride = 1u;
    sl->tks.last_step_tick = (u16)tkd_tick();
    return 0u;
}

u32 obi_pre(u32 handle)
{
    u32 hdr, ty, f;
    const u8 *o, *t;
    if (!obi_on) return 0u;
    o = nmx_obj(handle, &hdr);
    if (!o) return 0u;
    ty = o[0x64];
    f = *(const u32 *)(o + 4);
    if (ty == 1u || ty == 2u || ty == 3u || ty == 4u)
        return tick_phys_sleep_try(handle, o, ty, f);
    if (ty != 6u && ty != 10u && ty != 11u) return 0u;
    if (f & 0x2000u) OBI_REJ(0);
    if (f & 0x10000u) OBI_REJ(1);
    if (*(const u16 *)(o + 0x86)) OBI_REJ(2);
    if (*(const u32 *)(o + 0xC8) != 0xFFFFFFFFu || *(const u32 *)(o + 0xCC) != 0xFFFFFFFFu) OBI_REJ(3);
    if (ty == 6u && (o[0x1A4] & 1u)) {
        if (tick_phys_sleep_try(handle, o, ty, f)) return 1u;
        OBI_REJ(4);
    }
    t = (const u8 *)ip_tag(*(const u32 *)o);
    if (!t) OBI_REJ(5);
    if (*(const u32 *)(t + 0x7C) != 0xFFFFFFFFu) {
        u32 fl = *(const u16 *)(o + 0xB6), sh = *(const u32 *)(o + 0x8C);
        if ((fl & 0x3060u) || !(sh == 0u || sh > 0x7F800000u || (fl & 4u))) OBI_REJ(6);
        if (*(const u32 *)(o + 0xB0) != 0xFFFFFFFFu || *(const u32 *)(o + 0xAC) != 0xFFFFFFFFu) OBI_REJ(6);
    }
    if (*(const u32 *)(t + 0x108) | *(const u32 *)(t + 0x10C)) OBI_REJ(7);
    if (*(const int *)(t + 0x158) > 0) OBI_REJ(8);
    if ((t[0x24] & 1u) && *(const int *)(t + 0x164) > 0) OBI_REJ(9);
    if (*(const u32 *)(t + 0x34) != 0xFFFFFFFFu && *(const u32 *)(t + 0x44) != 0xFFFFFFFFu) OBI_REJ(10);
    obi_cand++;
    if (obi_on < 2u) return 0u;
    if (!nmx_pre(handle)) OBI_REJ(11);
    if (obi_on == 3u) {
        u32 n = 0x1A8u / 4u, k;
        obi_vo = (const u32 *)o; obi_vn = n;
        for (k = 0; k < n; k++) obi_vb[k] = obi_vo[k];
        obi_ver++;
        return 2u;
    }
    obi_skip++;
    return 1u;
}

void obi_post(void)
{
    u32 k;
    for (k = 0; k < obi_vn; k++) {
        if (obi_vb[k] != obi_vo[k]) {
            obi_bad++; obi_bad_off = k * 4u; obi_bad_ty = ((const u8 *)obi_vo)[0x64];
            break;
        }
    }
    obi_vn = 0u;
}
