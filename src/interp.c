/* interp.c - Interpolation v2 (#95, #260): universal SE(3) rigid-parent & canonical-alpha
 * (included by occ.c: MMX / SSE1 only, -march=pentium3 -Os -mno-sse2, cdecl, xmm0-7 saved by asm).
 *
 *   1. Canonical alpha = frac timeline (t_render = (T - 1) + alpha, zero ip_fmax ratchet):
 *      monotonic per 30 Hz sim tick T, clean reset on tick advance/cut/load, exact 1.0f
 *      pass-through and 0 B RAM in main menu (STK_MAP_TYPE == 2) and locked 30 FPS.
 *   2. director_update (0xBD90F) & observer_update (0xBD92D) run on canonical tick-T objects.
 *   3. ip_begin() before 0xBCB30 (@0xBD977): Pass 0 blends root dynamic objects; Passes 1-2
 *      apply exact SE(3) rigid parent delta dM = M_parent_blend * M_parent_cur^-1 to attached
 *      children/grandchildren (obj+0xCC, node +0xD0; static parent -> normal blend); seated
 *      vehicle cameras (0x11DF50 FP & 0x11E750 3P) re-anchor via ip2_reanchor_cam(dM); on-foot
 *      FP translates by (u_blend - u_cur) keeping native 60 Hz look; cutscenes ([0x2FA31C]) untouched.
 *   4. ip_end() restores every blended object and observer camera right after 0xBCB30. */
#ifdef H7_INTERP_HOSTTEST
#ifndef H7_TYPES_DEFINED
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef short s16; typedef int s32;
#define H7_TYPES_DEFINED 1
#endif
#ifdef H7_INTERP_ISA_CHECK
static inline float sse_sqrt(float x) { float r; __asm__("sqrtss %1, %0" : "=x"(r) : "x"(x)); return r; }
#define STOCK_MEMMOVE(d, s, n) __builtin_memmove((d), (s), (n))
#else
#include <math.h>
#include <string.h>
#define sse_sqrt(x) sqrtf(x)
#define STOCK_MEMMOVE(d, s, n) memmove((d), (s), (n))
#endif
#define S291_SCOPE(x) ((void)0)
#else
#include "helpers.h"
#endif

#define IP_MAXOBJ 2048u
#define IP_NODEF 13u                    /* scale, fwd(3), left(3), up(3), pos(3) */
#define IP_MAXNODES 128u
#define IP_JUMP2 (4.0f * 4.0f)          /* > 4 wu/tick: teleport, no blend */
#define IP_OBS ((float *)0x271550u)
#define IP_OBS_SZ (0x29Cu / 4u)
#define IP_NOBS 4u
#define IP_SEEN_BITS 11u
#define IP_MAXATT 256u

struct ip_ent { u32 handle; u32 off; u16 nodes; u16 sv_idx; float c[3]; }; /* 24 B */
struct ip_sv  { float *obj; u32 off; u16 nodes; u16 pad; u32 hnd; };       /* 16 B */
typedef struct { float r[9]; float p[3]; } ip2_xform_t;
typedef struct { float pos[3], fwd[3], up[3]; } ip2_cam_t;
typedef struct { float accum_us; float prev_alpha; u32 tick_seq; u32 valid; } ip2_clock_t;

struct ip_ent *ip_prev;
float *ip_pool; u32 ip_pool_n;
struct ip_sv *ip_svl;
float *ip_save; u32 ip_save_n;
u32 *ip_seen;                           /* 2048 x { datum, frame } (shared with tick.c/seam_pf.c/ip_mark) */
u32 ip_on, ip_low, ip_ready, ip_ticked, ip_nticks, ip_nsv;
float ip_alpha;
u32 ip_alpha1000, ip_peak, ip_tick_nodes, ip_hdr_on = 1u;
u32 ip_frame = 16u, ip_seen_on = 1u, ip_unseen, ip_unseen_pk;
u32 ip_big, ip_huge, ip_big_peak, ip_huge_peak;
struct { u32 n, nodes, full, jump; } ip_st;
u32 pp_ip_need_nodes(u32 nodes);        /* present_pacing.c */

#ifdef DETCTR
enum { I3_TE, I3_TB, I3_TS, I3_TN, I3_TR, I3_BP, I3_BC, I3_BS, I3_BK, I3_BN, I3_BX, I3_BH, I3_BM, I3_BJ, I3_BB, I3_EC, I3_EH, I3_ER, I3_N };
enum { I3X_HASHN, I3X_BLENDN, I3X_NODEN, I3X_SEENN, I3X_TCHK, I3X_TBAD, I3X_HDR, I3X_N };
u32 i3_en = 1, i3_chk, i3_ab;
u32 i3_n[I3_N] __attribute__((aligned(4))), i3_c[I3_N] __attribute__((aligned(4))), i3_m0[I3_N] __attribute__((aligned(4))), i3_m1[I3_N] __attribute__((aligned(4))), i3_x[I3X_N] __attribute__((aligned(4)));
#endif

static inline void ip_copy(float *d, const float *s, u32 n) { STOCK_MEMMOVE(d, s, n * sizeof *d); }
static inline float ip_rsq(float x)     /* 1/sqrt, one Newton step (used by tick.c too) */
{
#if defined(H7_INTERP_HOSTTEST) && !defined(__SSE__)
    return 1.0f / sqrtf(x);
#else
    float r; __asm__("rsqrtss %1, %0" : "=x"(r) : "x"(x));
    return r * (1.5f - 0.5f * x * r * r);
#endif
}

/* ---- Core v2 pure primitives (branchless, PIII-safe, compiled directly by hosttest) ---- */
static inline u32 ip2_want_active(u32 ip_en, u32 map_type, u32 locked30)
{ return (u32)(ip_en != 0u) & (u32)(map_type != 2u) & (u32)(locked30 == 0u); }

static inline float ip2_clamp01(float a)
{ a = (a > 0.0f) ? a : 0.0f; return (a < 1.0f) ? a : 1.0f; }

static inline float ip2_sync_alpha(ip2_clock_t *ck, u32 tick_id, float frac, u32 locked30)
{
    float a = ip2_clamp01(frac);
    u32 same = (u32)(ck->valid != 0u) & (u32)(tick_id == ck->tick_seq);
    float floor_a = same ? ck->prev_alpha : 0.0f;
    a = (a < floor_a) ? floor_a : a;
    a = locked30 ? 1.0f : a;
    ck->tick_seq = tick_id; ck->prev_alpha = a; ck->valid = (u32)(locked30 == 0u);
    return a;
}

static inline float ip2_step_alpha(ip2_clock_t *ck, u32 dt_us, u32 nticks, u32 locked30)
{
    const float kTick = 33333.333f;
    float acc = ck->accum_us + (float)dt_us - (float)nticks * kTick;
    acc = (acc > 0.0f) ? acc : 0.0f;
    acc = (acc < kTick) ? acc : kTick;
    ck->accum_us = locked30 ? 0.0f : acc;
    return ip2_sync_alpha(ck, ck->tick_seq + nticks, acc * (1.0f / kTick), locked30);
}

static inline void ip2_node_to_xform(ip2_xform_t *x, const float *nd)
{
    x->r[0] = nd[1]; x->r[1] = nd[4]; x->r[2] = nd[7];
    x->r[3] = nd[2]; x->r[4] = nd[5]; x->r[5] = nd[8];
    x->r[6] = nd[3]; x->r[7] = nd[6]; x->r[8] = nd[9];
    x->p[0] = nd[10]; x->p[1] = nd[11]; x->p[2] = nd[12];
}

/* Exact SE(3) rigid parent delta dM = B * C^-1 for orthonormal row-major 3x3 R + translation p. */
static void ip2_se3_delta(ip2_xform_t *d, const ip2_xform_t *b, const ip2_xform_t *c)
{
    u32 i, j;
    for (i = 0u; i < 3u; i++) {
        for (j = 0u; j < 3u; j++)
            d->r[i * 3u + j] = b->r[i * 3u] * c->r[j * 3u] + b->r[i * 3u + 1u] * c->r[j * 3u + 1u] + b->r[i * 3u + 2u] * c->r[j * 3u + 2u];
        d->p[i] = b->p[i] - (d->r[i * 3u] * c->p[0] + d->r[i * 3u + 1u] * c->p[1] + d->r[i * 3u + 2u] * c->p[2]);
    }
}
static inline void ip2_apply_vec3(float out[3], const float r[9], const float v[3])
{
    float x = v[0], y = v[1], z = v[2];
    out[0] = r[0] * x + r[1] * y + r[2] * z; out[1] = r[3] * x + r[4] * y + r[5] * z; out[2] = r[6] * x + r[7] * y + r[8] * z;
}
static inline void ip2_apply_node(float *dst, const ip2_xform_t *d, const float *src)
{
    float np[3];
    dst[0] = src[0];
    ip2_apply_vec3(dst + 1, d->r, src + 1); ip2_apply_vec3(dst + 4, d->r, src + 4); ip2_apply_vec3(dst + 7, d->r, src + 7);
    ip2_apply_vec3(np, d->r, src + 10);
    dst[10] = np[0] + d->p[0]; dst[11] = np[1] + d->p[1]; dst[12] = np[2] + d->p[2];
}
static inline void ip2_reanchor_cam(ip2_cam_t *cam, const ip2_xform_t *d)
{
    float np[3];
    ip2_apply_vec3(np, d->r, cam->pos);
    cam->pos[0] = np[0] + d->p[0]; cam->pos[1] = np[1] + d->p[1]; cam->pos[2] = np[2] + d->p[2];
    ip2_apply_vec3(cam->fwd, d->r, cam->fwd); ip2_apply_vec3(cam->up, d->r, cam->up);
}

static inline void ip_m2q(const float *m, float *q)
{
    float m00 = m[0], m10 = m[1], m20 = m[2], m01 = m[3], m11 = m[4], m21 = m[5], m02 = m[6], m12 = m[7], m22 = m[8];
    float tr = m00 + m11 + m22, s;
    if (tr > 0.0f) {
        s = 1.0f / (sse_sqrt(tr + 1.0f) * 2.0f);
        q[3] = 0.25f / s; q[0] = (m21 - m12) * s; q[1] = (m02 - m20) * s; q[2] = (m10 - m01) * s;
    } else if (m00 > m11 && m00 > m22) {
        s = 1.0f / (sse_sqrt(1.0f + m00 - m11 - m22) * 2.0f);
        q[3] = (m21 - m12) * s; q[0] = 0.25f / s; q[1] = (m01 + m10) * s; q[2] = (m02 + m20) * s;
    } else if (m11 > m22) {
        s = 1.0f / (sse_sqrt(1.0f + m11 - m00 - m22) * 2.0f);
        q[3] = (m02 - m20) * s; q[0] = (m01 + m10) * s; q[1] = 0.25f / s; q[2] = (m12 + m21) * s;
    } else {
        s = 1.0f / (sse_sqrt(1.0f + m22 - m00 - m11) * 2.0f);
        q[3] = (m10 - m01) * s; q[0] = (m02 + m20) * s; q[1] = (m12 + m21) * s; q[2] = 0.25f / s;
    }
}

static inline void ip_q2m(const float *q, float *m)
{
    float x = q[0], y = q[1], z = q[2], w = q[3];
    m[0] = 1.0f - 2.0f * (y * y + z * z); m[1] = 2.0f * (x * y + w * z);        m[2] = 2.0f * (x * z - w * y);
    m[3] = 2.0f * (x * y - w * z);        m[4] = 1.0f - 2.0f * (x * x + z * z); m[5] = 2.0f * (y * z + w * x);
    m[6] = 2.0f * (x * z + w * y);        m[7] = 2.0f * (y * z - w * x);        m[8] = 1.0f - 2.0f * (x * x + y * y);
}

static inline void ip_node(float *d, const float *p, const float *c, float a)
{
    float qp[4], qc[4], q[4], dot, l, r;
    d[0] = p[0] + (c[0] - p[0]) * a;
    d[10] = p[10] + (c[10] - p[10]) * a; d[11] = p[11] + (c[11] - p[11]) * a; d[12] = p[12] + (c[12] - p[12]) * a;
    ip_m2q(p + 1, qp); ip_m2q(c + 1, qc);
    dot = qp[0] * qc[0] + qp[1] * qc[1] + qp[2] * qc[2] + qp[3] * qc[3];
    if (dot < 0.0f) { qc[0] = -qc[0]; qc[1] = -qc[1]; qc[2] = -qc[2]; qc[3] = -qc[3]; dot = -dot; }
    if (dot < 0.7071f) { ip_big++; if (dot < 0.2588f) ip_huge++; }
    q[0] = qp[0] + (qc[0] - qp[0]) * a; q[1] = qp[1] + (qc[1] - qp[1]) * a;
    q[2] = qp[2] + (qc[2] - qp[2]) * a; q[3] = qp[3] + (qc[3] - qp[3]) * a;
    l = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
    if (!(l > 1e-8f)) { ip_copy(d + 1, c + 1, 9u); return; }
    r = ip_rsq(l); q[0] *= r; q[1] *= r; q[2] *= r; q[3] *= r;
    ip_q2m(q, d + 1);
}

static inline int ip_same(const float *p, const float *c)
{
    const u32 *pw = (const u32 *)p, *cw = (const u32 *)c; u32 k;
    if (pw[10] != cw[10] || pw[11] != cw[11] || pw[12] != cw[12]) return 0;
    for (k = 0u; k < 10u; k++) if (pw[k] != cw[k]) return 0;
    return 1;
}

/* ---- Xbox runtime hooks (compiled in Xbox XBE builds and 32-bit ISA check) ---- */
#if !defined(H7_INTERP_HOSTTEST) || defined(H7_INTERP_ISA_CHECK)

static ip2_clock_t ip_clk;
static ip2_cam_t   ip_obs_save[IP_NOBS] __attribute__((aligned(4)));
static u32         ip_obs_mask;

static inline u32 ip_tag(u32 handle)
{
    u32 tags = *(const u32 *)0x39CE24u;
    if (handle == 0xFFFFFFFFu || !tags) return 0u;
    return *(const u32 *)(tags + (handle & 0xFFFFu) * 32u + 0x14u);
}

static float *ip_nodes(const u8 *o, u32 *n)
{
    s32 off = *(const s16 *)(o + 0x1A2u); u32 def, mdl, c;
    *n = 0u;
    if (off < 0x1A4 || off > 0x4000 || !(def = ip_tag(*(const u32 *)o))) return 0;
    if (!(mdl = ip_tag(*(const u32 *)(def + 0x34u)))) return 0;
    c = *(const u32 *)(mdl + 0xB8u);
    if (c == 0u || c > IP_MAXNODES) return 0;
    *n = c;
    return (float *)(o + off);
}

static inline int ip_blendable_t(u32 t) { return t <= 5u || t == 7u; }
static inline int ip_blendable(const u8 *o) { return ip_blendable_t(o[0x64]); }

static int ip_is_local_unit(u32 hnd)
{
    const u8 *pcg = *(const u8 * const *)0x276794u; u32 j;
    if (!pcg) return 0;
    for (j = 0u; j < IP_NOBS; j++) if (*(const u32 *)(pcg + 0x10u + j * 0x40u) == hnd) return 1;
    return 0;
}

static int ip_was_seen(const u8 *o, u32 hdr, u32 max)
{
    u32 lvl;
    for (lvl = 0u; lvl < 4u; lvl++) {
        u32 h = ((u32)o * 0x9E3779B1u) >> (32u - IP_SEEN_BITS), ph;
        if (ip_seen[2u * h] == (u32)o && ip_frame - ip_seen[2u * h + 1u] <= 2u) return 1;
        ph = *(const u32 *)(o + 0xCCu);
        if (ph == 0xFFFFFFFFu || (ph & 0xFFFFu) >= max) return 0;
        {
            const u8 *hh = (const u8 *)(hdr + (ph & 0xFFFFu) * 12u);
            if (*(const u16 *)hh != (u16)(ph >> 16) || !(o = *(const u8 * const *)(hh + 8u))) return 0;
        }
    }
    return 0;
}

void ip_tick(void)
{
    S291_SCOPE(S9_IPT);
    u32 arr = *(const u32 *)0x2FC6ACu, hdr, max, i, used = 0u;
    ip_ticked = 1u; ip_nticks++;
    if (!ip_on || !ip_prev || !ip_pool || !arr) { ip_ready = 0u; return; }
    hdr = *(const u32 *)(arr + 0x34u); max = *(const u16 *)(arr + 0x20u);
    if (!hdr) { ip_ready = 0u; return; }
    if (max > IP_MAXOBJ) max = IP_MAXOBJ;
    ip_tick_nodes = 0u;
    for (i = 0u; i < IP_MAXOBJ; i++) {
        struct ip_ent *e = &ip_prev[i]; const u8 *h, *o; float *nd; u32 n, hnd, tp;
        e->handle = 0u; e->sv_idx = 0u;
        if (i >= max) continue;
        h = (const u8 *)(hdr + i * 12u);
        if (*(const u16 *)h == 0u || (ip_hdr_on && !ip_blendable_t(h[3]))) continue;
        o = *(const u8 * const *)(h + 8u);
        if (!o || !ip_blendable(o)) continue;
        hnd = ((u32)*(const u16 *)h << 16) | i; tp = o[0x64];
        if (tp != 1u && tp != 5u && !ip_is_local_unit(hnd) && ip_seen_on && ip_seen)
            if (!ip_was_seen(o, hdr, max)) { ip_unseen++; continue; }
        if (!(nd = ip_nodes(o, &n))) continue;
        ip_tick_nodes += n;
        if (used + n * IP_NODEF > ip_pool_n) {
            if (!pp_ip_need_nodes(ip_tick_nodes) || used + n * IP_NODEF > ip_pool_n) continue;
            e = &ip_prev[i];
        }
        e->handle = hnd; e->nodes = (u16)n; e->off = used;
        e->c[0] = ((const float *)o)[0x50 / 4]; e->c[1] = ((const float *)o)[0x54 / 4]; e->c[2] = ((const float *)o)[0x58 / 4];
        ip_copy(ip_pool + used, nd, n * IP_NODEF);
        used += n * IP_NODEF;
    }
    ip_ready = 1u;
}

static inline void ip_obs_get(u32 i, ip2_cam_t *c)
{
    const float *o = IP_OBS + i * IP_OBS_SZ;
    c->pos[0] = o[0]; c->pos[1] = o[1]; c->pos[2] = o[2]; c->fwd[0] = o[8]; c->fwd[1] = o[9]; c->fwd[2] = o[10]; c->up[0] = o[11]; c->up[1] = o[12]; c->up[2] = o[13];
}
static inline void ip_obs_put(u32 i, const ip2_cam_t *c)
{
    float *o = IP_OBS + i * IP_OBS_SZ;
    o[0] = c->pos[0]; o[1] = c->pos[1]; o[2] = c->pos[2]; o[8] = c->fwd[0]; o[9] = c->fwd[1]; o[10] = c->fwd[2]; o[11] = c->up[0]; o[12] = c->up[1]; o[13] = c->up[2];
}

static float *ip2_push_save(u32 idx, u8 *o, u32 hnd, const float *nd, u32 n, u32 *sv_p)
{
    u32 m = n * IP_NODEF, sv = *sv_p; float *cs;
    if (sv + m + 3u > ip_save_n || ip_nsv >= IP_MAXOBJ) { ip_st.full++; return 0; }
    ip_svl[ip_nsv].obj = (float *)o; ip_svl[ip_nsv].off = sv;
    ip_svl[ip_nsv].nodes = (u16)n;   ip_svl[ip_nsv].hnd = hnd;
    ip_prev[idx].sv_idx = (u16)(++ip_nsv);
    ip_copy(ip_save + sv, (const float *)(o + 0x50u), 3u);
    cs = ip_save + sv + 3u; ip_copy(cs, nd, m);
    *sv_p = sv + m + 3u; ip_st.n++; ip_st.nodes += n;
    return cs;
}

static u32 ip2_parent_delta(u32 p_hnd, s32 p_node, ip2_xform_t *d)
{
    u32 pix = p_hnd & 0xFFFFu, si;
    if (p_hnd == 0xFFFFFFFFu || pix >= IP_MAXOBJ) return 0u;
    si = ip_prev[pix].sv_idx;
    if (!si || ip_svl[si - 1u].hnd != p_hnd) return 0u;
    {
        const struct ip_sv *ps = &ip_svl[si - 1u]; const u8 *po = (const u8 *)ps->obj;
        u32 kn = ((u32)p_node < (u32)ps->nodes) ? (u32)p_node : 0u;
        ip2_xform_t xb, xc;
        ip2_node_to_xform(&xb, (const float *)(po + *(const s16 *)(po + 0x1A2u)) + kn * IP_NODEF);
        ip2_node_to_xform(&xc, ip_save + ps->off + 3u + kn * IP_NODEF);
        ip2_se3_delta(d, &xb, &xc);
        return 1u;
    }
}

static void ip2_blend_obj(u32 idx, u8 *o, u32 hnd, float a, u32 *sv_p)
{
    struct ip_ent *e = &ip_prev[idx]; float *nd, *pc, *pn, *cs, dx, dy, dz; u32 n, k, m;
    if (e->handle != hnd || !(nd = ip_nodes(o, &n)) || n != e->nodes) return;
    pc = (float *)(o + 0x50u); dx = pc[0] - e->c[0]; dy = pc[1] - e->c[1]; dz = pc[2] - e->c[2];
    if (dx * dx + dy * dy + dz * dz > IP_JUMP2) { ip_st.jump++; return; }
    m = n * IP_NODEF; pn = ip_pool + e->off;
    for (k = 0u; k < m; k++) if (pn[k] != nd[k]) break;
    if (k == m && dx == 0.0f && dy == 0.0f && dz == 0.0f) return;
    for (k = 0u; k < n; k++) {
        const float *p = pn + k * IP_NODEF + 10u, *c = nd + k * IP_NODEF + 10u;
        float ex = c[0] - p[0] - dx, ey = c[1] - p[1] - dy, ez = c[2] - p[2] - dz;
        if (ex * ex + ey * ey + ez * ez > IP_JUMP2) { ip_st.jump++; return; }
    }
    if (!(cs = ip2_push_save(idx, o, hnd, nd, n, sv_p))) return;
    pc[0] = e->c[0] + dx * a; pc[1] = e->c[1] + dy * a; pc[2] = e->c[2] + dz * a;
    for (k = 0u; k < n; k++)
        if (!ip_same(pn + k * IP_NODEF, cs + k * IP_NODEF))
            ip_node(nd + k * IP_NODEF, pn + k * IP_NODEF, cs + k * IP_NODEF, a);
}

static void ip2_reanchor_observers(u32 hdr, u32 max)
{
    const u8 *sc = *(const u8 * const *)0x2FA31Cu, *pcg = *(const u8 * const *)0x276794u; u32 j;
    if ((sc && sc[0]) || !pcg) return;
    for (j = 0u; j < IP_NOBS; j++) {
        u32 cam_fn = *(const u32 *)(0x271100u + j * 0xF8u), u_hnd, u_idx, p_hnd; const u8 *hh, *u;
        if (cam_fn != 0x11E750u && cam_fn != 0x11DF50u) continue;
        u_hnd = *(const u32 *)(pcg + 0x10u + j * 0x40u); u_idx = u_hnd & 0xFFFFu;
        if (u_hnd == 0xFFFFFFFFu || u_idx >= max) continue;
        hh = (const u8 *)(hdr + u_idx * 12u); u = *(const u8 * const *)(hh + 8u);
        if (*(const u16 *)hh != (u16)(u_hnd >> 16) || !u) continue;
        p_hnd = *(const u32 *)(u + 0xCCu);
        if (p_hnd != 0xFFFFFFFFu) {
            ip2_xform_t dM; ip2_cam_t cam;
            if (!ip2_parent_delta(p_hnd, (s32)(signed char)u[0xD0u], &dM)) continue;
            ip_obs_get(j, &ip_obs_save[j]); ip_obs_mask |= 1u << j;
            cam = ip_obs_save[j]; ip2_reanchor_cam(&cam, &dM); ip_obs_put(j, &cam);
        } else {
            u32 si = ip_prev[u_idx].sv_idx;
            if (!si || ip_svl[si - 1u].hnd != u_hnd) continue;
            ip_obs_get(j, &ip_obs_save[j]); ip_obs_mask |= 1u << j;
            {
                const float *ub = (const float *)(u + 0x50u), *uc = ip_save + ip_svl[si - 1u].off;
                ip2_cam_t cam = ip_obs_save[j];
                cam.pos[0] += ub[0] - uc[0]; cam.pos[1] += ub[1] - uc[1]; cam.pos[2] += ub[2] - uc[2];
                ip_obs_put(j, &cam);
            }
        }
    }
}

void ip_begin(void)
{
    S291_SCOPE(S9_IPB);
    u32 arr = *(const u32 *)0x2FC6ACu, hdr, max, i, sv = 0u, natt = 0u, pass;
    u16 att[IP_MAXATT]; const u8 *gt = *(const u8 * const *)0x2F8CA0u; float a;
    ip_nsv = 0u; ip_obs_mask = 0u; ip_nticks = 0u; ip_ticked = 0u;
    ip_st.n = ip_st.nodes = ip_st.full = ip_st.jump = 0u; ip_big = ip_huge = 0u;
    if (!ip_on || !gt || !gt[0] || !gt[1] || gt[2]) { ip_clk.valid = 0u; ip_alpha = 1.0f; ip_alpha1000 = 1000u; return; }
    ip_frame++; if (ip_unseen > ip_unseen_pk) ip_unseen_pk = ip_unseen; ip_unseen = 0u;
    a = ip2_sync_alpha(&ip_clk, *(const u32 *)(gt + 0x0Cu),
                       *(const float *)(gt + 0x1Cu) * (*(const float *)(gt + 0x18u) * 30.0f), 0u);
    ip_alpha = a; ip_alpha1000 = (u32)(a * 1000.0f);
    if (!ip_ready || a >= 1.0f || !arr || !ip_prev || !ip_svl || !ip_save) return;
    hdr = *(const u32 *)(arr + 0x34u); max = *(const u16 *)(arr + 0x20u);
    if (!hdr) return;
    if (max > IP_MAXOBJ) max = IP_MAXOBJ;
    for (i = 0u; i < max; i++) {
        const u8 *h = (const u8 *)(hdr + i * 12u); u8 *o; u32 hnd;
        if (*(const u16 *)h == 0u || (ip_hdr_on && !ip_blendable_t(h[3]))) continue;
        if (!(o = *(u8 * const *)(h + 8u)) || !ip_blendable(o)) continue;
        hnd = ((u32)*(const u16 *)h << 16) | i;
        if (*(const u32 *)(o + 0xCCu) != 0xFFFFFFFFu) { if (natt < IP_MAXATT) att[natt++] = (u16)i; continue; }
        ip2_blend_obj(i, o, hnd, a, &sv);
    }
    for (pass = 0u; pass < 2u; pass++) {
        for (i = 0u; i < natt; i++) {
            u32 idx = att[i], hnd, n, k; const u8 *h = (const u8 *)(hdr + idx * 12u);
            u8 *o = *(u8 * const *)(h + 8u); ip2_xform_t dM;
            if (ip_prev[idx].sv_idx) continue;
            hnd = ((u32)*(const u16 *)h << 16) | idx;
            if (ip2_parent_delta(*(const u32 *)(o + 0xCCu), (s32)(signed char)o[0xD0u], &dM)) {
                float *nd = ip_nodes(o, &n), *pc = (float *)(o + 0x50u), *cs, nc[3];
                if (!nd || !(cs = ip2_push_save(idx, o, hnd, nd, n, &sv))) continue;
                ip2_apply_vec3(nc, dM.r, pc); pc[0] = nc[0] + dM.p[0]; pc[1] = nc[1] + dM.p[1]; pc[2] = nc[2] + dM.p[2];
                for (k = 0u; k < n; k++) ip2_apply_node(nd + k * IP_NODEF, &dM, cs + k * IP_NODEF);
            } else if (pass == 1u) ip2_blend_obj(idx, o, hnd, a, &sv);
        }
    }
    ip2_reanchor_observers(hdr, max);
    if (ip_st.n > ip_peak) ip_peak = ip_st.n;
    if (ip_big > ip_big_peak) ip_big_peak = ip_big;
    if (ip_huge > ip_huge_peak) ip_huge_peak = ip_huge;
}

void ip_end(void)
{
    S291_SCOPE(S9_IPE);
    u32 j, arr = *(const u32 *)0x2FC6ACu, hdr = 0u, max = 0u;
    if (ip_nsv && arr) { hdr = *(const u32 *)(arr + 0x34u); max = *(const u16 *)(arr + 0x20u); }
    for (j = 0u; j < ip_nsv; j++) {
        u8 *o = (u8 *)ip_svl[j].obj; u32 n = ip_svl[j].nodes, off = ip_svl[j].off, hd = ip_svl[j].hnd, ix = hd & 0xFFFFu;
        const u8 *h = (const u8 *)(hdr + ix * 12u);
        if (ip_prev && ix < IP_MAXOBJ) ip_prev[ix].sv_idx = 0u;
        if (!hdr || ix >= max || *(const u16 *)h != (u16)(hd >> 16) || *(u8 * const *)(h + 8u) != o) continue;
        ip_copy((float *)(o + 0x50u), ip_save + off, 3u);
        ip_copy((float *)(o + *(const s16 *)(o + 0x1A2u)), ip_save + off + 3u, n * IP_NODEF);
    }
    ip_nsv = 0u;
    for (j = 0u; j < IP_NOBS; j++) if (ip_obs_mask & (1u << j)) ip_obs_put(j, &ip_obs_save[j]);
    ip_obs_mask = 0u;
}
#endif
