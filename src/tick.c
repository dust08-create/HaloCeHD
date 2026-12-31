/* tick.c - exact per-object tick optimizations (node-matrix skip + inert-object skip).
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
static mem_handle_t tick_h_tbl;                   /* #1380 Wave B1: MEM_LIFE_MAP CONTINUOUS tick_tables (0 -> 44 KiB) */
static void *tick_tbl_base;

MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, TICK_NMX_BYTES, TICK_NMX_BYTES,
                 0u, MEM_PRIO_DEFAULT, 0u, PQ_TICK);

static void tick_tables_rebind(void *base, uint32_t granted, void *ctx)
{
    u32 k;
    (void)ctx;
    if (!base || granted < TICK_NMX_BYTES) {
        tick_tbl_base = 0;
        nmx_t = 0; nmx_fck = 0; nmx_nn = 0;
        return;
    }
    if (base != tick_tbl_base) {
        nmx_t = (struct nmx_e *)base;
        nmx_fck = (u32 *)(nmx_t + NMX_N);
        nmx_nn = (u8 *)(nmx_fck + NMX_N);
        for (k = 0; k < NMX_N; k++) nmx_t[k].h = 0u;
    }
    tick_tbl_base = base;
}

static void tick_tables_release(void)
{
    if (tick_h_tbl.id) mem_release(&tick_h_tbl);
    tick_tbl_base = 0;
    nmx_t = 0; nmx_fck = 0; nmx_nn = 0;
}

static int tick_tables_ensure(void)
{
    if (*(volatile const u16 *)STK_MAP_TYPE == 2u) {
        if (tick_h_tbl.id) tick_tables_release();
        return 0;
    }
    if (!tick_h_tbl.id) {
        static const mem_client_desc_t d = {
            .contract = { .req = { 0xC119u, 64u, 0u, TICK_NMX_BYTES, TICK_NMX_BYTES,
                (u16)MEM_PRIO_DEFAULT, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU,
                (u8)MEM_OOM_DEGRADE, 0u }, .step_bytes = 0u,
                .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0u },
            .fixed_hdr_bytes = 0u, .elem_bytes = 4096u, .grow_quantum = 4096u,
            .disk_max_bytes = 0u, .on_rebind = tick_tables_rebind, .ctx = 0,
            .client_id = 0xC119u, .pf_stage = PQ_TICK, .domain = MEM_DOM_CPU_CACHE, .base_prio = MEM_PRIO_DEFAULT
        };
        if (mem_pressure_active()) return 0;        /* #1380 zero-veto: the exact-skip tables are a pure optimisation; none while RAM is tight */
        if (mem_bind_client(&tick_h_tbl, &d) > (u32)MEM_ST_DEGRADED) return 0;
    } else if (mem_pending_shrink(&tick_h_tbl)) {
        (void)mem_ack_shrink(&tick_h_tbl, MEM_REPORT_NONE);
        tick_tables_rebind((void *)(uintptr_t)tick_h_tbl.base_addr, tick_h_tbl.granted_bytes, 0);
    } else if (!nmx_t) {
        if (mem_pressure_active()) return 0;        /* #1380: stay at the 0 B floor under pressure (else nmx_pre regrows 44 KiB every call) */
        (void)mem_need(&tick_h_tbl, TICK_NMX_BYTES >> 12);
    }
    return nmx_t != 0;
}

/* before 0x8DDF0(handle): 1 = skip the call. Fast path (entry valid for this handle): the input hash + the bounds
 * tripwire, every line prefetched up front; the tag lookups only when an object (re)registers. */
u32 nmx_pre(u32 handle)
{
    S291_SCOPE(S9_NMPRE);                           /* #291 S0 */
    u32 hdr, def, f1, f2, n;
    const u8 *o;
    struct nmx_e *e;
#ifdef DETCTR
    u32 s291_mod_was = 0;
#endif
    nmx_vf = 0; nmx_pend = 0;
    o = nmx_obj(handle, &hdr);
    if (!o) return 0;
#ifdef DETCTR
    if (s291_on) {
        if (*(const u32 *)(o + 0x7C) == 0xFFFFFFFFu) s291_x[S9X_NOGRAPH]++;
        s291_mod_was = s291_mod[handle & 2047u]; s291_mod[handle & 2047u] = 1;
    }   /* #291 S0: assume it runs; the skip below clears it */
#endif
    if (!nmx_on || *(const u32 *)(o + 0x7C) != 0xFFFFFFFFu) return 0;   /* (animated: never exact-skipped) */
    nmx_calls++;
    if (!nmx_t && !tick_tables_ensure()) { return 0; }
    e = &nmx_t[handle & (NMX_N - 1u)];
    __builtin_prefetch(e);
    __builtin_prefetch(o); __builtin_prefetch(o + 0x20); __builtin_prefetch(o + 0x40);
    __builtin_prefetch(o + 0x60); __builtin_prefetch(o + 0x80); __builtin_prefetch(o + 0xC0);
    if (!nmx_fp(o, hdr, &f1, &f2)) { e->h = 0; return 0; }
    if (e->h == handle && e->f1 == f1 && e->f2 == f2) {
        nmx_elig++;
        if (nmx_cheap(o) != e->ck) nmx_extc++;      /* someone else wrote the outputs: recompute */
        else if (nmx_on >= 2u) {
            nmx_skip++;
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
#else
    (void)cyc;
#endif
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

/* ---- INERT OBJECTS (exact): the objects loop's CALL object_update 0x8FB70 (ECX handle) @0x90294 -> obi_wrap.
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
