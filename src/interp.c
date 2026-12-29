/* interp.c - FRAME INTERPOLATION (included at the end of occ.c: same module, same rules:
 * MMX / SSE1 only, cdecl, the asm side saves xmm0-7 around every call, no float returns).
 *
 * Halo runs its game state in whole 30 Hz ticks (0x109760 from game_time_update 0xFA920) and
 * renders the newest tick: above 30 fps every tick was drawn 2+ times. Here:
 *   ip_tick    before EVERY tick (CALL 0x109760 @0xFAB11): snapshot the state the tick is about
 *                to replace -> after the frame's tick loop 'prev' = the state before its last tick
 *                (and the objects themselves hold 'cur').
 *   ip_begin   before render (CALL 0xBCB30 @0xBD977): every object / observer camera is set to
 *                prev + (cur - prev) * alpha, cur saved; ip_end right after render restores cur,
 *                so game logic never sees a blended value.
 *   alpha = min(1, frac + frame dt) in ticks (frac = game time remainder [gt+0x1C] s * 30 * speed):
 *   the frame right after a tick shows part of the step, the last frame before the next tick the
 *   whole tick: a tick is fully on screen on the same refresh as without interpolation at 30 fps
 *   (no added latency vs stock), at 30 fps alpha is always 1 (no-op).
 *
 * Objects (data array [0x2FC6AC], +0x34 headers of 12 B: +0 salt, +8 datum): datum +0x50 bounding
 * sphere centre, +0x64 type, word +0x1A2 offset of the node matrices (0x34 B: scale, forward,
 * left, up, position; world space), node count = model tag (def +0x34) +0xB8.
 * Observer cameras 0x271550 + i * 0x29C: +0 position, +0x20 forward, +0x2C up, +0x38 fov (the
 * observer is updated every frame from the tick state: prev = the raw camera of the last frame
 * before the frame's first tick). */
#ifndef H7_INTERP_TICK_HOSTTEST
#include "helpers.h"
#else
#include <stdint.h>
#include <string.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;
typedef int16_t  s16;
#define S291_SCOPE(x) ((void)0)
#define STOCK_MEMMOVE(d, s, n) memmove((d), (s), (n))
#endif
#include "tick_sched.h"

u32  tick_any_reduced(void);
u32  tick_will_step(u32 idx, u32 cur_tick);
void tick_interp_params(u32 idx, u32 cur_tick, u8 *out_stride, u8 *out_ticks_since);

#define IP_MAXOBJ   2048
#define IP_NODEF    13                 /* floats per node matrix */
#define IP_MAXNODES 128
#define IP_JUMP2    (4.0f * 4.0f)      /* > 4 world units in one tick: teleport, no blend */
#define IP_OBS      ((float *)0x271550)
#define IP_OBS_SZ   (0x29C / 4)
#define IP_NOBS     4

struct ip_ent { u32 handle; u32 off; u16 nodes; u16 pad; float c[3]; };   /* 24 B */
struct ip_sv  { float *obj; u32 off; u16 nodes; u16 hb; u32 hnd; };       /* restore list (16 B; hnd: salt << 16 | index) */

/* pools: set by the asm side (ExAllocatePool) */
struct ip_ent *ip_prev;                /* IP_MAXOBJ entries */
float *ip_pool;  u32 ip_pool_n;        /* prev node floats (capacity in floats) */
struct ip_sv *ip_svl;                  /* IP_MAXOBJ entries */
float *ip_save;  u32 ip_save_n;        /* saved cur floats */

u32 ip_on;                             /* option (asm) */
u32 ip_low;                            /* interpolate below 30 FPS too (asm, A/B) */
u32 ip_ready;                          /* a prev snapshot exists */
u32 ip_ticked;                         /* a tick ran since the last render */
u32 ip_nticks;                         /* ticks since the last render */
u32 ip_nsv;                            /* entries in the restore list */
float ip_alpha;                        /* last alpha (overlay / tests) */
u32 ip_alpha1000;
u32 ip_peak;                           /* most objects blended in a frame since the overlay read it */
/* per-frame node detection (pools from the asm side) */
u8  *ip_aux;                           /* one block from the asm side (IP_AUX_BYTES), carved below */
#define IP_HN       (65536 / 13 + 1)   /* nodes per pool (IP_POOL_FLOATS / 13) */
#define IP_AUX_BYTES (IP_HN * 4 * 2 + IP_MAXOBJ * (16 + 1 + 4))
u32 *ip_hash;                          /* per prev-pool node: hash of cur at the last render */
u32  ip_hn;                            /* dynamic hash capacity = ip_pool_n / 13 + 1 (#1344) */
u32  ip_tick_nodes;                    /* live nodes requested in last ip_tick (#1344) */
u32 *ip_pfh;                           /* IP_MAXOBJ: object handle the mask belongs to */
#ifndef H7_INTERP_TICK_HOSTTEST
static u32 ip_hvalid;                  /* ip_hash holds last render's values for the current layout */
#endif
u32 *ip_bhash;                         /* per save-pool node: hash of the blended value written */
u32 *ip_pfm;                           /* IP_MAXOBJ x 4 words: nodes seen changing between ticks */
u8  *ip_pfd;                           /* IP_MAXOBJ: frames left before that mask is forgotten */
u32 ip_pffix = 1;                      /* A/B: per-frame nodes follow the blended root (1) / blended as is (0) */
u32 ip_pf_obj, ip_pf_nodes, ip_w_obj, ip_w_nodes;          /* this frame */
u32 pp_ip_need_nodes(u32 nodes); /* present_pacing.c (#1359/#1360) */
u32 ip_pf_obj_pk, ip_pf_nodes_pk, ip_w_obj_pk, ip_w_nodes_pk; /* peaks for the overlay */
float ip_fmax;                         /* decaying max of frac (constant-lag rule) */
#ifndef H7_INTERP_TICK_HOSTTEST
static u32 ip_fhold;
#endif
struct { u32 n, nodes, full, jump; } ip_st;   /* last render: objects blended, nodes, pool full, jumps */

/* #303 (#218 B1): where ip_tick / ip_begin / ip_end spend their time, per stage. TELEM only (the I3_* macros are empty in the other flavours: 0 release bytes);
 * recorded one row per Present by src/dev/i303.c next to the #291 row (src/dev/s291.c, same recording window). A LAP closes the stage that just ran: its
 * calls, native TSC cycles and the P6 counters (PMC0 = L2_LINES_IN, programmed at boot; PMC1 = DCU_LINES_IN, set while armed) are added to the stage's
 * slot and the clock is read again (so the lap's own cost is in no stage). Stages, ip_tick (per slot of the 2048-slot header walk): TE slot empty (or past
 * the table), TB datum null / not blendable, TS ip_was_seen, TN ip_nodes, TR record + node copy; ip_begin: BP alpha and prologue, BC ip_cams, BS loop
 * set-up, per slot BK no record, BN ip_nodes, BX the #291 counting block, BH per-frame node hashes, BM centre jump test + node compare, BJ per-node jump
 * test, BB save + blend + follow + blend hash; ip_end per saved object: EC handle check, EH rewrite hash, ER restore copies. */
#ifdef DETCTR
enum { I3_TE, I3_TB, I3_TS, I3_TN, I3_TR, I3_BP, I3_BC, I3_BS, I3_BK, I3_BN, I3_BX, I3_BH, I3_BM, I3_BJ, I3_BB, I3_EC, I3_EH, I3_ER, I3_N };
enum { I3X_HASHN, I3X_BLENDN, I3X_NODEN, I3X_SEENN, I3X_TCHK, I3X_TBAD, I3X_HDR, I3X_N };   /* nodes hashed / blended / copied by ip_tick, objects ip_was_seen looked at, header type checked / != datum +0x64 */
u32 i3_en = 1, i3_chk, i3_ab;                                               /* PC pokes: laps on (0 = scopes only, no lap cost) / verify the header type byte against the datum / A/B: ip_hdr_on flips every render, the row carries its state */
u32 i3_n[I3_N] __attribute__((aligned(4))), i3_c[I3_N] __attribute__((aligned(4))), i3_m0[I3_N] __attribute__((aligned(4))), i3_m1[I3_N] __attribute__((aligned(4))), i3_x[I3X_N] __attribute__((aligned(4)));      /* this frame: laps, cycles, L2 lines in, L1 lines in, counts */
static u32 i3_t, i3_p0, i3_p1;
static inline __attribute__((always_inline)) u32 i3_pmc(u32 n) { u32 lo, hi; __asm__ volatile("rdpmc" : "=a"(lo), "=d"(hi) : "c"(n)); return lo; }
static inline __attribute__((always_inline)) u32 i3_tsc(void) { u32 lo, hi; __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi)); return lo; }
static inline __attribute__((always_inline)) void i3_mark(void) { i3_t = i3_tsc(); i3_p0 = i3_pmc(0); i3_p1 = i3_pmc(1); }
static __attribute__((noinline)) void i3_lap(u32 c)
{
    u32 t = i3_tsc(), a = i3_pmc(0), b = i3_pmc(1);
    i3_n[c]++; i3_c[c] += t - i3_t; i3_m0[c] += a - i3_p0; i3_m1[c] += b - i3_p1;
    i3_mark();
}
#ifndef DETCTR                                /* (#779: the per-slot tests of the #303 laps are a --det-ctr build's) */
#define I3_T0()      do { } while (0)
#define I3_LAP(c)    do { } while (0)
#define I3_XADD(i, v) do { } while (0)
#define I3_TYPECHK(h) do { } while (0)
#define I3_AB()      do { } while (0)
#define I3_HDRMARK() do { } while (0)
#else
#define I3_T0()      do { if (s291_on && i3_en) i3_mark(); } while (0)
#define I3_LAP(c)    do { if (s291_on && i3_en) i3_lap(c); } while (0)
#define I3_XADD(i, v) do { if (s291_on && i3_en) i3_x[i] += (v); } while (0)
#define I3_AB()      do { if (s291_on && i3_ab) ip_hdr_on ^= 1u; } while (0)
#define I3_HDRMARK() do { if (s291_on) i3_x[I3X_HDR] += ip_hdr_on; } while (0)
#define I3_TYPECHK(h) do { if (s291_on && i3_chk) { const u8 *d_ = *(const u8 * const *)((h) + 8); if (d_) { i3_x[I3X_TCHK]++; if (d_[0x64] != (h)[3]) i3_x[I3X_TBAD]++; } } } while (0)
#endif
#else
#define I3_T0()      do { } while (0)
#define I3_LAP(c)    do { } while (0)
#define I3_XADD(i, v) do { } while (0)
#define I3_TYPECHK(h) do { } while (0)
#define I3_AB()      do { } while (0)
#define I3_HDRMARK() do { } while (0)
#endif

/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
#ifndef H7_INTERP_TICK_HOSTTEST
static float ip_cam_last[IP_NOBS][10] __attribute__((aligned(4))), ip_cam_prev[IP_NOBS][10] __attribute__((aligned(4))), ip_cam_save[IP_NOBS][10] __attribute__((aligned(4)));   /* 10 floats used (pos / fwd / up / fov) */
static u32 ip_cam_have, ip_cam_cut;
#endif
/* (tried drawing cameras that move between ticks raw (CAMPF): HW: heavy judder even
 * driving straight - the vehicle camera moves between ticks but still steps with them. Removed in
 * pace6; the real fix is blending before the director / observer, ROADMAP section 2.) */

#ifndef H7_INTERP_TICK_HOSTTEST
static inline u32 ip_tag(u32 handle)
{
    u32 tags = *(const u32 *)0x39CE24;
    if (handle == 0xFFFFFFFFu || !tags) return 0;
    return *(const u32 *)(tags + (handle & 0xFFFF) * 32 + 0x14);
}

/* node matrices / count of a datum (0 = none) */
static float *ip_nodes(const u8 *o, u32 *n)
{
    s32 off = *(const s16 *)(o + 0x1A2);
    u32 def, mdl, c;
    *n = 0;
    if (off < 0x1A4 || off > 0x4000) return 0;
    def = ip_tag(*(const u32 *)o);
    if (!def) return 0;
    mdl = ip_tag(*(const u32 *)(def + 0x34));
    if (!mdl) return 0;
    c = *(const u32 *)(mdl + 0xB8);
    if (c == 0 || c > IP_MAXNODES) return 0;
    *n = c;
    return (float *)(o + off);
}
#else
static float *ip_nodes(const u8 *o, u32 *n);
#endif

static inline int ip_blendable_t(u32 t) { return t <= 5 || t == 7; }   /* skip scenery, controls, light fixtures, placeholders, sound scenery */
static inline int ip_blendable(const u8 *o) { return ip_blendable_t(o[0x64]); }
/* #303 B1: the object header (12 B, in the table the walk reads anyway) carries the object type at +3 (u16 salt, u8 flags, u8 type, s16 cluster, s16 size, ptr)
 * = the datum's +0x64. Testing it first skips the non-blendable objects (about half of all slots on b30) without a cache miss on their datum. 1 = A/B switch. */
u32 ip_hdr_on = 1;

static inline void ip_copy(float *d, const float *s, u32 n)
{
    /* Game-thread snapshots / blend / restore only; disjoint float arrays (or
     * identical pointers), bounded by the node pools. Copy bits, including NaNs.
     * Stock's integer copy leaves the live interpolation SSE / x87 state alone. */
    STOCK_MEMMOVE(d, s, n * sizeof *d);
}

/* governor LAZY INTERPOLATION (profile, b30 at stock speed, 30 FPS target: ip_tick + ip_begin = ~7% of all CPU
 * work, all of it wasted at a steady 30 FPS: every frame has exactly one tick -> alpha 1 (nothing blended) and no
 * frame without a tick (the per-frame node hashes are never compared). After ip_lazy_n such renders in a row the
 * tick snapshot and the node hashing stop; the first frame that would blend (alpha < 1: below 30 FPS with ip_low,
 * or above 30) shows the newest tick unblended (= stock) and turns them back on. ip_lazy_n 0 = always on. */
u32 ip_lazy_n = 90, ip_quiet, ip_lazy, ip_lazy_frames;
/* governor SEEN-ONLY SNAPSHOTS: objects (projectiles excepted) are snapshotted (and so blended / hashed) only if they
 * or an object they are attached to (parent chain +0xCC) were in the render list in the last 2 renders
 * (obj_wrap -> ip_mark: seen[hash(datum)] = datum, ip_frame). An object coming into view is drawn at the newest
 * tick on its first frame (at most ~1 tick ahead of the rest, once). ip_seen_on 0 = every object (A/B). */
#define IP_SEEN_BITS 11
u32 *ip_seen;                            /* 2048 x { datum, frame } (pool) */
u32 ip_frame = 16, ip_seen_on = 1, ip_unseen, ip_unseen_pk;
#ifndef H7_INTERP_TICK_HOSTTEST
typedef u32 ip_hdr_t;
static inline int ip_tick_table(ip_hdr_t *hdr_out, u32 *max_out)
{
    u32 arr = *(const u32 *)0x2FC6AC, hdr;
    if (!arr) return 0;
    hdr = *(const u32 *)(arr + 0x34);
    if (!hdr) return 0;
    *hdr_out = hdr;
    *max_out = *(const u16 *)(arr + 0x20);
    return 1;
}
static inline const u8 *ip_tick_hdr(ip_hdr_t hdr, u32 i) { return (const u8 *)(hdr + i * 12u); }
static inline u32 ip_tick_cur(void) { u32 gt = *(const u32 *)0x2F8CA0; return gt ? *(const u32 *)(gt + 0xC) : 0u; }
static int ip_was_seen(const u8 *o, u32 hdr, u32 max)
{
    u32 lvl;
    for (lvl = 0; lvl < 4; lvl++) {
        u32 h = ((u32)o * 0x9E3779B1u) >> (32 - IP_SEEN_BITS), ph;
        if (ip_seen[2 * h] == (u32)o && ip_frame - ip_seen[2 * h + 1] <= 2u) return 1;
        ph = *(const u32 *)(o + 0xCC);                 /* parent object */
        if (ph == 0xFFFFFFFFu || (ph & 0xFFFF) >= max) return 0;
        {
            const u8 *hh = (const u8 *)(hdr + (ph & 0xFFFF) * 12);
            if (*(const u16 *)hh != (u16)(ph >> 16)) return 0;
            o = *(const u8 * const *)(hh + 8);
            if (!o) return 0;
        }
    }
    return 0;
}
#else
typedef uintptr_t ip_hdr_t;
static int ip_tick_table(ip_hdr_t *hdr_out, u32 *max_out);
static const u8 *ip_tick_hdr(ip_hdr_t hdr, u32 i);
static u32 ip_tick_cur(void);
static int ip_was_seen(const u8 *o, ip_hdr_t hdr, u32 max);
#endif
/* before every game tick */
void ip_tick(void)
{
    S291_SCOPE(S9_IPT);                                   /* #291 S0 */
    ip_hdr_t hdr;
    u32 max, i, used = 0, cur_tick, stage, old_n = ip_pool_n;
    float *dst_pool;
    I3_T0();
    I3_HDRMARK();
    ip_ticked = 1;
    ip_nticks++;
    if (ip_lazy) { ip_ready = 0; return; }
    if (!ip_on || !ip_prev || !ip_pool || !ip_tick_table(&hdr, &max)) { ip_ready = 0; return; }
    if (max > IP_MAXOBJ) max = IP_MAXOBJ;
    cur_tick = ip_tick_cur();
    /* #1415: when reduced-rate (15/10 Hz) objects exist, stage new prev pool in ip_save so
     * skipped objects preserve their last-stepped prev snapshot across the stride window. */
    stage = (ip_ready && ip_save && ip_save_n >= ip_pool_n && tick_any_reduced()) ? 1u : 0u;
    dst_pool = stage ? ip_save : ip_pool;
    ip_tick_nodes = 0;
    for (i = 0; i < IP_MAXOBJ; i++) {
        struct ip_ent *e = &ip_prev[i];
        const u8 *h, *o;
        float *nd; u32 n, hnd, keep_prev = 0u;
        u32 prev_h = e->handle, prev_off = e->off;
        u16 prev_n = e->nodes;
        float prev_c0 = e->c[0], prev_c1 = e->c[1], prev_c2 = e->c[2];
        e->handle = 0;
        if (i >= max) { I3_LAP(I3_TE); continue; }
        h = ip_tick_hdr(hdr, i);
        if (*(const u16 *)h == 0) { I3_LAP(I3_TE); continue; }
        I3_TYPECHK(h);
        if (ip_hdr_on && !ip_blendable_t(h[3])) { I3_LAP(I3_TB); continue; }
        o = *(const u8 * const *)(h + 8);
        if (!o || !ip_blendable(o)) { I3_LAP(I3_TB); continue; }
        if (o[0x64] != 5u && ip_seen_on && ip_seen) {          /* (before the tag lookups) */
            int sn = ip_was_seen(o, hdr, max);
            I3_LAP(I3_TS); I3_XADD(I3X_SEENN, 1);
            if (!sn) { ip_unseen++; continue; }
        }
        nd = ip_nodes(o, &n);
        I3_LAP(I3_TN);
        if (!nd) continue;
        ip_tick_nodes += n;
        if (used + n * IP_NODEF > ip_pool_n) {
            if (stage) {
                /* Flush staged objects 0..i-1 into ip_pool BEFORE pp_ip_need_nodes() / mem_copy_reloc()
                 * relocates & shifts ip_save, preventing torn snapshots on mid-loop growth (#1415). */
                if (used) ip_copy(ip_pool, ip_save, used);
                stage = 0u;
                dst_pool = ip_pool;
            }
            if (!pp_ip_need_nodes(ip_tick_nodes) || used + n * IP_NODEF > ip_pool_n) continue;
            e = &ip_prev[i]; /* re-latch after mem_copy_reloc() */
            dst_pool = ip_pool;
        }
        hnd = ((u32)*(const u16 *)h << 16) | i;
        if (stage && prev_h == hnd && prev_n == (u16)n && prev_off + n * IP_NODEF <= old_n &&
            !tick_will_step(i, cur_tick))
            keep_prev = 1u;
        e->handle = hnd;
        e->nodes = (u16)n;
        e->off = used;
        if (keep_prev) {
            e->c[0] = prev_c0; e->c[1] = prev_c1; e->c[2] = prev_c2;
            ip_copy(dst_pool + used, ip_pool + prev_off, n * IP_NODEF);
        } else {
            e->c[0] = ((const float *)o)[0x50 / 4];
            e->c[1] = ((const float *)o)[0x54 / 4];
            e->c[2] = ((const float *)o)[0x58 / 4];
            ip_copy(dst_pool + used, nd, n * IP_NODEF);
        }
        used += n * IP_NODEF;
        I3_LAP(I3_TR); I3_XADD(I3X_NODEN, n);
    }
    if (stage && used) ip_copy(ip_pool, ip_save, used);
    ip_ready = 1;
}

#ifndef H7_INTERP_TICK_HOSTTEST

static inline float ip_rsq(float x)                    /* 1/sqrt, one Newton step */
{
    float r;
    __asm__("rsqrtss %1, %0" : "=x"(r) : "x"(x));
    return r * (1.5f - 0.5f * x * r * r);
}

static inline void ip_lerp3n(float *d, const float *p, const float *c, float a)
{
    float x = p[0] + (c[0] - p[0]) * a, y = p[1] + (c[1] - p[1]) * a, z = p[2] + (c[2] - p[2]) * a;
    float l = x * x + y * y + z * z;
    if (l > 1e-12f) { float r = ip_rsq(l); x *= r; y *= r; z *= r; }
    d[0] = x; d[1] = y; d[2] = z;
}

/* Quaternion rotation follows the shortest arc, correct up to 180 degrees
 * per tick (wheels / fast turns). Per-axis nlerp is wrong beyond 90 degrees;
 * snapping those nodes to the current tick would produce 30 Hz stepping. */
u32 ip_big, ip_huge;                   /* nodes rotating > 90 / > 150 degrees in one tick (this render) */
u32 ip_big_peak, ip_huge_peak;

/* columns X = forward (m[0..2]), Y = left (m[3..5]), Z = up (m[6..8]) -> q = (x, y, z, w) */
static inline void ip_m2q(const float *m, float *q)
{
    float m00 = m[0], m10 = m[1], m20 = m[2], m01 = m[3], m11 = m[4], m21 = m[5], m02 = m[6], m12 = m[7], m22 = m[8];
    float tr = m00 + m11 + m22, s;
    if (tr > 0.0f) {
        s = sse_sqrt(tr + 1.0f) * 2.0f; s = 1.0f / s;
        q[3] = 0.25f / s; q[0] = (m21 - m12) * s; q[1] = (m02 - m20) * s; q[2] = (m10 - m01) * s;
    } else if (m00 > m11 && m00 > m22) {
        s = sse_sqrt(1.0f + m00 - m11 - m22) * 2.0f; s = 1.0f / s;
        q[3] = (m21 - m12) * s; q[0] = 0.25f / s; q[1] = (m01 + m10) * s; q[2] = (m02 + m20) * s;
    } else if (m11 > m22) {
        s = sse_sqrt(1.0f + m11 - m00 - m22) * 2.0f; s = 1.0f / s;
        q[3] = (m02 - m20) * s; q[0] = (m01 + m10) * s; q[1] = 0.25f / s; q[2] = (m12 + m21) * s;
    } else {
        s = sse_sqrt(1.0f + m22 - m00 - m11) * 2.0f; s = 1.0f / s;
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

/* one node: d = blend(p, c); position / scale lerp */
static inline void ip_node(float *d, const float *p, const float *c, float a)
{
    d[0] = p[0] + (c[0] - p[0]) * a;
    d[10] = p[10] + (c[10] - p[10]) * a;
    d[11] = p[11] + (c[11] - p[11]) * a;
    d[12] = p[12] + (c[12] - p[12]) * a;
    float qp[4], qc[4], q[4], dot, l, r;
    ip_m2q(p + 1, qp); ip_m2q(c + 1, qc);
    dot = qp[0] * qc[0] + qp[1] * qc[1] + qp[2] * qc[2] + qp[3] * qc[3];
    if (dot < 0.0f) { qc[0] = -qc[0]; qc[1] = -qc[1]; qc[2] = -qc[2]; qc[3] = -qc[3]; dot = -dot; }
    if (dot < 0.7071f) { ip_big++; if (dot < 0.2588f) ip_huge++; }
    q[0] = qp[0] + (qc[0] - qp[0]) * a; q[1] = qp[1] + (qc[1] - qp[1]) * a;
    q[2] = qp[2] + (qc[2] - qp[2]) * a; q[3] = qp[3] + (qc[3] - qp[3]) * a;
    l = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
    if (!(l > 1e-8f)) { ip_copy(d + 1, c + 1, 9); return; }
    r = ip_rsq(l); q[0] *= r; q[1] *= r; q[2] *= r; q[3] *= r;
    ip_q2m(q, d + 1);
}

/* #291 S3 (#1067 C2): a node bit-identical prev -> cur needs no blend. The
 * caller's nd already holds cur, and ip_node would only renormalize the basis
 * through the quaternion round-trip. Bitwise, as ip_h: +0/-0 differ (the blend
 * runs, preserving its exact result) and an identical NaN payload is unchanged
 * and stays exactly as cur (no arithmetic propagates it). Position first: a
 * translating node's basis is usually identical, so it fails fast; a rotating
 * node fails in the basis loop. Per-frame (mk) nodes are unaffected: ip_follow
 * / the cur copy still runs after this loop and overwrites them. */
static inline int ip_same(const float *p, const float *c)
{
    const u32 *pw = (const u32 *)p, *cw = (const u32 *)c; u32 k;
    if (pw[10] != cw[10] || pw[11] != cw[11] || pw[12] != cw[12]) return 0;
    for (k = 0; k < 10; k++) if (pw[k] != cw[k]) return 0;   /* scale + basis */
    return 1;
}

static inline u32 ip_h(const float *v)
{
    const u32 *w = (const u32 *)v; u32 h = 0x811C9DC5u, k;
    for (k = 0; k < IP_NODEF; k++) h = (h ^ w[k]) * 0x01000193u;
    return h;
}

/* node k follows the blended root: d = B0 * C0^-1 * C (rigid, with the root's scale ratio) */
static inline void ip_follow(float *d, const float *b0, const float *c0, const float *c)
{
    float sr = (c0[0] != 0.0f) ? b0[0] / c0[0] : 1.0f, v[3];
    int ax;
    for (ax = 0; ax < 4; ax++) {
        const float *src; float t[3], x, y, z;
        if (ax < 3) src = c + 1 + ax * 3;
        else { t[0] = c[10] - c0[10]; t[1] = c[11] - c0[11]; t[2] = c[12] - c0[12]; src = t; }
        x = c0[1] * src[0] + c0[2] * src[1] + c0[3] * src[2];
        y = c0[4] * src[0] + c0[5] * src[1] + c0[6] * src[2];
        z = c0[7] * src[0] + c0[8] * src[1] + c0[9] * src[2];
        v[0] = b0[1] * x + b0[4] * y + b0[7] * z;
        v[1] = b0[2] * x + b0[5] * y + b0[8] * z;
        v[2] = b0[3] * x + b0[6] * y + b0[9] * z;
        if (ax < 3) { d[1 + ax * 3] = v[0]; d[2 + ax * 3] = v[1]; d[3 + ax * 3] = v[2]; }
        else { d[10] = b0[10] + v[0] * sr; d[11] = b0[11] + v[1] * sr; d[12] = b0[12] + v[2] * sr; }
    }
    d[0] = c[0] * sr;
}

/* alpha = frac + L (ticks; frac = game-time remainder after the frame's ticks, fdt = this frame's
 * dt): the drawn time is g - 1 + L (g = game time) - evenly spaced whenever frame times are.
 *   fdt <= 1 (30+ FPS):  L = fdt     -> the last frame before the next tick shows the newest tick
 *                                       (60 FPS: 0.5 / 1, 30 FPS: always 1 = stock).
 *   fdt  > 1 (< 30 FPS): stock shows the newest tick (1, 2, 1, 2 ticks per frame at 20 FPS:
 *                        judder). (ip_low): L = fdt - ceil(fdt) + 1, at least 0.5 (20 FPS
 *                        locked: frac 0 / 0.5 -> alpha 0.5 / 1: exactly 1.5 ticks per frame; the
 *                        drawn state is at most half a tick behind the newest). */
static float ip_compute_alpha(void)
{
    const u8 *gt = *(const u8 * const *)0x2F8CA0;
    float spd, fdt, L, a;
    if (!gt || !gt[0] || !gt[1] || gt[2]) return 1.0f;    /* no game / not running / paused */
    spd = *(const float *)(gt + 0x18) * 30.0f;
    fdt = *(const float *)0x2E3680 * (float)*(const u8 *)0x2E36BE * spd;
    L = fdt;
    a = *(const float *)(gt + 0x1C) * spd;                /* frac */
    if (ip_low) {                                          /* (the governor never sheds this) */
        /* CONSTANT LAG: Halo's game time is already the frame's planned flip time
         * (vblank mode: dt = target - previous target), so drawing at g - m (m = the largest
         * recent frac) is evenly spaced against the display at any cadence. With vsync frac is
         * 0 or 0.5 (a refresh = half a tick): m = 0.5 (60 / 48 / 40 / 24 / 20 FPS) or 0 (30). */
        if (a >= ip_fmax - 0.001f) { if (a > ip_fmax) ip_fmax = a; ip_fhold = 32; }
        else if (ip_fhold) ip_fhold--;                    /* held while the cadence repeats it */
        else { ip_fmax -= 1.0f / 64.0f; if (ip_fmax < 0.0f) ip_fmax = 0.0f; }
        L = 1.0f - ip_fmax;
    }
    a += L;
    if (!(a > 0.0f)) a = 0.0f;                            /* (NaN too) */
    if (a > 1.0f) a = 1.0f;
    return a;
}

/* observer cameras: 13 floats = position 3, forward 3, up 3, fov 1 (+3 spare) */
static inline void ip_cam_get(int i, float *v)
{
    const float *o = IP_OBS + i * IP_OBS_SZ;
    v[0] = o[0]; v[1] = o[1]; v[2] = o[2];
    v[3] = o[8]; v[4] = o[9]; v[5] = o[10];
    v[6] = o[11]; v[7] = o[12]; v[8] = o[13];
    v[9] = o[14];
}
static inline void ip_cam_put(int i, const float *v)
{
    float *o = IP_OBS + i * IP_OBS_SZ;
    o[0] = v[0]; o[1] = v[1]; o[2] = v[2];
    o[8] = v[3]; o[9] = v[4]; o[10] = v[5];
    o[11] = v[6]; o[12] = v[7]; o[13] = v[8];
    o[14] = v[9];
}

/* the observer camera is computed once per FRAME, so after k ticks in one frame (< 30 FPS)
 * its 'prev' (the last frame's camera) is k ticks old while the objects' prev is 1 tick old. Drawn
 * time = (newest tick - 1) + a  ->  camera fraction across its k-tick span = (a + k - 1) / k
 * (pace1-3 used a over k ticks: the camera lagged the world on 2-tick frames = rubber band). */
static void ip_cams(float a)
{
    int i;
    if (ip_nticks >= 2 && a < 1.0f) a = (a + (float)(ip_nticks - 1)) / (float)ip_nticks;
    for (i = 0; i < IP_NOBS; i++) {
        float cur[13], b[13], dx, dy, dz;
        ip_cam_get(i, cur);
        if (ip_ticked) {                                  /* the frame's tick(s): last raw camera = prev */
            if (ip_cam_have & (1u << i)) { ip_copy(ip_cam_prev[i], ip_cam_last[i], 10); ip_cam_cut &= ~(1u << i); }
            else ip_cam_cut |= 1u << i;
        }
        ip_copy(ip_cam_last[i], cur, 10);
        ip_copy(ip_cam_save[i], cur, 10);
        ip_cam_have |= 1u << i;
        if (a >= 1.0f || (ip_cam_cut & (1u << i))) continue;
        dx = cur[0] - ip_cam_prev[i][0]; dy = cur[1] - ip_cam_prev[i][1]; dz = cur[2] - ip_cam_prev[i][2];
        if (dx * dx + dy * dy + dz * dz > IP_JUMP2 ||
            cur[3] * ip_cam_prev[i][3] + cur[4] * ip_cam_prev[i][4] + cur[5] * ip_cam_prev[i][5] < 0.5f) {
            ip_cam_cut |= 1u << i;                        /* camera cut: hold until the next tick */
            continue;
        }
        b[0] = ip_cam_prev[i][0] + dx * a;
        b[1] = ip_cam_prev[i][1] + dy * a;
        b[2] = ip_cam_prev[i][2] + dz * a;
        ip_lerp3n(b + 3, ip_cam_prev[i] + 3, cur + 3, a);
        ip_lerp3n(b + 6, ip_cam_prev[i] + 6, cur + 6, a);
        b[9] = ip_cam_prev[i][9] + (cur[9] - ip_cam_prev[i][9]) * a;
        ip_cam_put(i, b);
    }
}

void ip_begin(void)
{
    S291_SCOPE(S9_IPB);                                   /* #291 S0 */
    u32 arr = *(const u32 *)0x2FC6AC, hdr, max, i, sv = 0, bn = 0, cmp;
    float a;
    I3_T0();
    I3_AB();
    ip_nsv = 0;
    ip_st.n = ip_st.nodes = ip_st.full = ip_st.jump = 0;
    ip_big = ip_huge = 0;
    ip_pf_obj = ip_pf_nodes = 0;
    if (!ip_on) { ip_ticked = 0; ip_nticks = 0; ip_cam_have = 0; ip_alpha = 1.0f; ip_alpha1000 = 1000; ip_hvalid = 0; return; }
    if (ip_aux && !ip_hash) {                             /* carve variable hash tables only (#1359/#1360) */
        u32 hn = ip_pool_n / IP_NODEF + 1u;
        u8 *q = ip_aux;
        ip_hn = hn;
        ip_hash = (u32 *)q;  q += hn * 4u;
        ip_bhash = (u32 *)q;
    }
    ip_frame++;
    if (ip_unseen > ip_unseen_pk) ip_unseen_pk = ip_unseen;
    ip_unseen = 0;
    a = ip_compute_alpha();
    ip_alpha = a; ip_alpha1000 = (u32)(a * 1000.0f);
#ifdef DETCTR
    s291_x[S9X_IPALPHA] = ip_alpha1000;                   /* #291 S0 */
#endif
    I3_LAP(I3_BP);
    ip_cams(ip_ready ? a : 1.0f);
    I3_LAP(I3_BC);
    ip_nticks = 0;
    cmp = ip_hvalid && !ip_ticked && ip_hash;             /* no tick since the last render: nodes must not have moved */
    { u32 red = tick_any_reduced();
      u32 cur_tick;
      { u32 gt = *(const u32 *)0x2F8CA0; cur_tick = gt ? *(const u32 *)(gt + 0xC) : 0u; }
      if (a < 0.999f || !ip_ticked || red) { ip_quiet = 0; ip_lazy = 0; }
      else if (ip_quiet < 0xFFFFu) ip_quiet++;
      if (ip_lazy_n && ip_quiet >= ip_lazy_n) { ip_lazy = 1; ip_lazy_frames++; }
      ip_ticked = 0;
      ip_hvalid = 0;
      if (!ip_ready || !arr || !ip_svl || !ip_save) return;
      if (a >= 1.0f && !red && (!ip_hash || ip_lazy)) return; /* nothing to blend, nothing to watch */
      hdr = *(const u32 *)(arr + 0x34);
      max = *(const u16 *)(arr + 0x20);
      if (!hdr) return;
      if (max > IP_MAXOBJ) max = IP_MAXOBJ;
      I3_LAP(I3_BS);
      for (i = 0; i < max; i++) {
        const struct ip_ent *e = &ip_prev[i];
        const u8 *h = (const u8 *)(hdr + i * 12);
        u8 *o, st = 1u, tss = 0u; float *nd, *pc, *pn, *cs, dx, dy, dz, oa; u32 n, k, m, *mk = 0, hb0;
        if (!e->handle || (e->handle >> 16) != *(const u16 *)h) { I3_LAP(I3_BK); continue; }
        o = *(u8 * const *)(h + 8);
        if (!o) { I3_LAP(I3_BK); continue; }
        nd = ip_nodes(o, &n);
        I3_LAP(I3_BN);
        if (!nd || n != e->nodes) continue;
#ifdef DETCTR
        if (s291_on) {                                    /* #291 S0 (A3): objects the render looks at; no graph; 0x8DDF0 did not run for them since the last render */
            s291_x[S9X_IPVIS]++; s291_x[S9X_IPNODES] += n;
            if (*(const u32 *)(o + 0x7C) == 0xFFFFFFFFu) s291_x[S9X_IPNG]++;
            if (!s291_mod[i & 2047u]) { s291_x[S9X_IPST]++; s291_x[S9X_IPSTN] += n; }
        }
#endif
        I3_LAP(I3_BX);
        if (ip_hash) {                                    /* per-frame node detection */
            u32 *hs = ip_hash + e->off / IP_NODEF, hit = 0;
            mk = ip_pfm + i * 4;
            if (ip_pfh[i] != e->handle) { ip_pfh[i] = e->handle; mk[0] = mk[1] = mk[2] = mk[3] = 0; ip_pfd[i] = 0; }
            for (k = 0; k < n; k++) {
                u32 hv = ip_h(nd + k * IP_NODEF);
                if (cmp && hv != hs[k]) { mk[k >> 5] |= 1u << (k & 31); hit++; }
                hs[k] = hv;
            }
            if (hit) { ip_pfd[i] = 120; ip_pf_obj++; ip_pf_nodes += hit; }
            else if (ip_pfd[i] && !--ip_pfd[i]) mk[0] = mk[1] = mk[2] = mk[3] = 0;
            if (!(mk[0] | mk[1] | mk[2] | mk[3])) mk = 0;
            I3_LAP(I3_BH); I3_XADD(I3X_HASHN, n);
        }
        oa = a;
        if (red) {
            tick_interp_params(i, cur_tick, &st, &tss);
            if (st > 1u) oa = tks_interp_alpha(tss, st, a);
        }
        if (oa >= 1.0f) continue;                         /* frame shows the newest tick: watch only */
        pc = (float *)(o + 0x50);
        dx = pc[0] - e->c[0]; dy = pc[1] - e->c[1]; dz = pc[2] - e->c[2];
        if (dx * dx + dy * dy + dz * dz > IP_JUMP2) { ip_st.jump++; I3_LAP(I3_BM); continue; }
        m = n * IP_NODEF;
        if (sv + m + 3 > ip_save_n || ip_nsv >= IP_MAXOBJ || bn + n > ip_hn) { ip_st.full++; break; }
        /* changed at all? (static objects: nothing to do) */
        pn = ip_pool + e->off;
        for (k = 0; k < m; k++) if (pn[k] != nd[k]) break;
#ifdef DETCTR
        if (s291_on) { s291_x[S9X_IPCMP]++; if (!s291_mod[i & 2047u] && !(k == m && dx == 0.0f && dy == 0.0f && dz == 0.0f)) s291_x[S9X_IPBAD]++; }   /* #291: predicted static but the compare found a change */
#endif
        I3_LAP(I3_BM);
        if (k == m && dx == 0.0f && dy == 0.0f && dz == 0.0f) continue;
        /* a node that jumped > 4 wu in the tick relative to the centre (pose switch, re-parent) -> the whole
         * object stays current, like a centre teleport (no lerp across the gap, no one-frame tear between nodes) */
        for (k = 0; k < n; k++) {
            const float *p = pn + k * IP_NODEF + 10, *c = nd + k * IP_NODEF + 10;
            float ex = c[0] - p[0] - dx, ey = c[1] - p[1] - dy, ez = c[2] - p[2] - dz;
            if (ex * ex + ey * ey + ez * ez > IP_JUMP2) break;
        }
        I3_LAP(I3_BJ);
        if (k < n) { ip_st.jump++; continue; }
        hb0 = bn;
        ip_svl[ip_nsv].obj = (float *)o; ip_svl[ip_nsv].off = sv; ip_svl[ip_nsv].nodes = (u16)n; ip_svl[ip_nsv].hb = (u16)hb0;
        ip_svl[ip_nsv].hnd = e->handle;
        ip_nsv++;
        ip_copy(ip_save + sv, pc, 3);
        cs = ip_save + sv + 3;                            /* saved current nodes */
        ip_copy(cs, nd, m);
        sv += m + 3;
        pc[0] = e->c[0] + dx * oa; pc[1] = e->c[1] + dy * oa; pc[2] = e->c[2] + dz * oa;
        for (k = 0; k < n; k++)                          /* #291 S3: unchanged nodes already hold cur in nd */
            if (!ip_same(pn + k * IP_NODEF, cs + k * IP_NODEF))
                ip_node(nd + k * IP_NODEF, pn + k * IP_NODEF, cs + k * IP_NODEF, oa);
        if (mk && ip_pffix) {
            if (!(mk[0] & 1u)) {                          /* per-frame nodes ride on the blended root */
                for (k = 1; k < n; k++)
                    if (mk[k >> 5] & (1u << (k & 31))) ip_follow(nd + k * IP_NODEF, nd, cs, cs + k * IP_NODEF);
            } else {                                      /* the root itself moves per frame: */
                for (k = 0; k < n; k++)                   /* its per-frame nodes stay current */
                    if (mk[k >> 5] & (1u << (k & 31))) ip_copy(nd + k * IP_NODEF, cs + k * IP_NODEF, IP_NODEF);
            }
        }
        if (ip_bhash) for (k = 0; k < n; k++) ip_bhash[bn + k] = ip_h(nd + k * IP_NODEF);
        bn += n;
        ip_st.n++; ip_st.nodes += n;
        I3_LAP(I3_BB); I3_XADD(I3X_BLENDN, n);
      }
    }
    ip_hvalid = 1;
    if (ip_st.n > ip_peak) ip_peak = ip_st.n;
    if (ip_big > ip_big_peak) ip_big_peak = ip_big;
    if (ip_huge > ip_huge_peak) ip_huge_peak = ip_huge;
    if (ip_pf_obj > ip_pf_obj_pk) ip_pf_obj_pk = ip_pf_obj;
    if (ip_pf_nodes > ip_pf_nodes_pk) ip_pf_nodes_pk = ip_pf_nodes;
}

/* hazard class: the restore re-resolves each saved object's handle (salt + index -> datum) and
 * skips it if the object was deleted or its slot recycled while rendering (no write through a stale pointer). */
void ip_end(void)
{
    S291_SCOPE(S9_IPE);                                   /* #291 S0 */
    u32 j, arr = *(const u32 *)0x2FC6AC, hdr = 0, max = 0;
    I3_T0();
    ip_w_obj = ip_w_nodes = 0;
    if (ip_nsv && arr) { hdr = *(const u32 *)(arr + 0x34); max = *(const u16 *)(arr + 0x20); }
    for (j = 0; j < ip_nsv; j++) {
        u8 *o = (u8 *)ip_svl[j].obj;
        u32 n = ip_svl[j].nodes, off = ip_svl[j].off, hd = ip_svl[j].hnd, ix = hd & 0xFFFFu;
        const u8 *h = (const u8 *)(hdr + ix * 12u);
        if (!hdr || ix >= max || *(const u16 *)h != (u16)(hd >> 16) || *(u8 * const *)(h + 8) != o) { I3_LAP(I3_EC); continue; }
        I3_LAP(I3_EC);
        if (ip_bhash) {                                   /* did rendering rewrite what we blended? */
            const float *nd = (const float *)(o + *(const s16 *)(o + 0x1A2));
            u32 k, w = 0;
            for (k = 0; k < n; k++) if (ip_h(nd + k * IP_NODEF) != ip_bhash[ip_svl[j].hb + k]) w++;
            if (w) { ip_w_obj++; ip_w_nodes += w; }
        }
        I3_LAP(I3_EH);
        ip_copy((float *)(o + 0x50), ip_save + off, 3);
        ip_copy((float *)(o + *(const s16 *)(o + 0x1A2)), ip_save + off + 3, n * IP_NODEF);
        I3_LAP(I3_ER);
    }
    ip_nsv = 0;
    if (ip_w_obj > ip_w_obj_pk) ip_w_obj_pk = ip_w_obj;
    if (ip_w_nodes > ip_w_nodes_pk) ip_w_nodes_pk = ip_w_nodes;
    if (ip_on) {
        int i;
        for (i = 0; i < IP_NOBS; i++) if (ip_cam_have & (1u << i)) ip_cam_put(i, ip_cam_save[i]);
    }
}
#endif /* !H7_INTERP_TICK_HOSTTEST */
