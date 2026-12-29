/* gov_waits.c - governor wait booking + CPU-lever hook logic (#55; #included by occ.c after gov.c).
 * Owns all wait-booking probes (retired src/asm/47_waits_limiter.asm in #1321) and CPU-lever hooks
 * (retired src/asm/53_cpu_levers.asm in #1317). g_wait_run is C-owned here alongside g_wait_all,
 * g_gw_gpu (gov.c), and g_pw_wait (present_pacing.c).
 *
 * Integer-only (no SSE / MMX / x87), so the stubs need no occ_xsave except where they already
 * had it (aip/att around the SSE pre-checks in tick.c). The region clock for the tick meters
 * is wl_rt below, defined OUTSIDE the no-sse region: rt_tsc() is always_inline pf_clk and
 * inlining it into a no-sse function is a target-option mismatch. Waits use the raw TSC
 * (wl_now), never the region clock, exactly as the asm rdtsc did. */
#define WL_STD __attribute__((stdcall))

/* the region clock (TELEM: the slow-down region point first, as RT_RDTSC did) */
static __attribute__((noinline)) u32 wl_rt(void) { return rt_tsc(); }
static __attribute__((noinline)) u32 wl_now(void) { return pf_now(); }

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

/* ---- wait booking (47_waits_limiter.asm) -------------------------------------------------
 * Kinds, in stub order. wl_begin stamps the wait; wl_end books it: every wait joins
 * *wait_all and *wait_run (the phase CPU subtracts the latter); the kind adds its own rows.
 * In the dev flavours the dev CPU inside the wait (a measured DPC interrupting it, already
 * booked by dev_end) is removed first, as DEV_WAIT_BEGIN/END did. The sites are
 * nonrecursive (the asm dev cells already were), so the stamps are per-kind globals. */
enum { WL_GW, WL_W3, WL_W10, WL_FLARE, WL_VBL, WL_LIM, WL_PACE };
static u32 wl_t0[7], wl_s0, wl_g0;         /* wl_s0: PACE_WAIT at LIM entry; wl_g0: g_ld_gpu at FLARE entry */
#if defined(TELEM) || defined(PLAYTEST)
static u32 wl_dev0[7];
#endif
static u8 wl_w10_on;                       /* the MakeRequestedSpace no-fence spin is running */

u32 g_ld_gpu, g_ld_frame, g_ld_n;          /* LOAD stats period sums (asm: g_ld_* equates) */
u32 g_gw_w3, g_gw_w10;                     /* cumulative TSC in the W3 / W10 spins (never reset) */
u32 g_lm_us;                               /* GPU us idle in the limiter (49_gpu_markers writes it) */
u32 g_wait_run;                            /* #1321: promoted from 49_gpu_markers.asm (phase CPU subtracts it) */
extern u32 g_wait_all, g_gw_gpu, g_pw_wait;
#if defined(TELEM) || defined(PLAYTEST)
u32 *dev_wait_all = &g_wait_all;
u32 *dev_pw_wait  = &g_pw_wait;
u32 *dev_wait_run = &g_wait_run;
u32 *dev_tsc_us   = &pf_tsc_us;
#endif
#ifdef H7_DBG_FLIGHT
void h7_crumb_push(u32 ms, u16 stage, u16 flags, u32 arg0, u32 arg1);
u32 g_h7_bot_seq;
u32 g_h7_bot_last[8];                      /* ret_eip, a1(fence), a2(flags), dev_put, dev_last_fence, notif_val, pfifo_put, pfifo_get */
#endif

#ifdef TELEM
u32 g_bot_kick;
u32 g_bot_break;
u32 bot_drill_req;
u32 bot_drill_res[4];
static void bot_drill_run(void);
#endif

void wl_begin(u32 k)
{
    wl_t0[k] = wl_now();
#if defined(TELEM) || defined(PLAYTEST)
    wl_dev0[k] = dev_total;
#endif
#ifdef H7_DBG_FLIGHT
    if (k == WL_GW) {
        u32 sp = (u32)(uintptr_t)&k;
        const volatile u32 *stk = (const volatile u32 *)sp;
        u32 ret_eip = stk[1], a1 = stk[2], a2 = stk[3];
        const volatile u32 *dev = *(const volatile u32 *const volatile *)0x192390u;
        u32 dev_put = 0u, dev_last = 0u, notif_val = 0u;
        u32 pf_put = *(const volatile u32 *)0xFD003240u; /* mmio-safe: Tier-2 H7_DBG_FLIGHT */
        u32 pf_get = *(const volatile u32 *)0xFD003244u; /* mmio-safe: Tier-2 H7_DBG_FLIGHT */
        if (dev) {
            const volatile u32 *np = (const volatile u32 *)dev[0x3F0u / 4u];
            dev_put = dev[0];
            dev_last = dev[0x1Cu / 4u];
            if (np) notif_val = *np;
        }
        g_h7_bot_seq++;
        g_h7_bot_last[0] = ret_eip; g_h7_bot_last[1] = a1; g_h7_bot_last[2] = a2;
        g_h7_bot_last[3] = dev_put; g_h7_bot_last[4] = dev_last; g_h7_bot_last[5] = notif_val;
        g_h7_bot_last[6] = pf_put;  g_h7_bot_last[7] = pf_get;
        H7_FLIGHT_LOG(H7_FLIGHT_CAT_WAIT, 0x10u, ret_eip, a1, wl_t0[k]);
        H7_FLIGHT_LOG(H7_FLIGHT_CAT_WAIT, 0x11u, dev_last, notif_val, dev_put);
        h7_crumb_push(g_h7_bot_seq, 0xB0u, (u16)a2, ret_eip, a1);
        h7_crumb_push(dev_put, 0xB1u, (u16)(pf_put == pf_get), dev_last, notif_val);
    }
#endif
    if (k == WL_W10) wl_w10_on = 1;
    if (k == WL_FLARE) wl_g0 = g_ld_gpu;
    if (k == WL_LIM) wl_s0 = pf_cyc[PQ_PACE_WAIT];
}

/* Books wait kind k into g_wait_all, g_wait_run, and g_gw_gpu (WL_GW..WL_FLARE) or
 * g_pw_wait (WL_VBL/WL_LIM). Returns 0 only for WL_W10 when the spin was not running. */
u32 wl_end(u32 k)
{
    u32 dt, book;
#ifdef TELEM
    if (bot_drill_req) { bot_drill_req = 0u; bot_drill_run(); }
#endif
    if (k == WL_W10) {
        if (!wl_w10_on) return 0;
        wl_w10_on = 0;
    }
    dt = wl_now() - wl_t0[k];
#if defined(TELEM) || defined(PLAYTEST)
    { u32 dv = dev_total - wl_dev0[k]; dt = dt > dv ? dt - dv : 0u; }
#endif
    book = dt;
    if (k <= WL_FLARE) {                   /* a CPU wait on the GPU (BlockOnTime / W3 / W10 / FLARE) */
#ifdef H7_DBG_FLIGHT
        if (k == WL_GW) {
            H7_FLIGHT_LOG(H7_FLIGHT_CAT_WAIT, 0x12u, g_h7_bot_last[0], dt, wl_now());
            h7_crumb_push(g_h7_bot_seq, 0xB2u, 0u, g_h7_bot_last[0], dt);
        }
#endif
        if (k == WL_W3) g_gw_w3 += dt;
        if (k == WL_W10) g_gw_w10 += dt;
        if (k == WL_FLARE) {
            u32 nested = g_ld_gpu - wl_g0;  /* subtract any nested BlockOnTime/W10 spin already booked inside 0x63460 */
            book = dt >= nested ? dt - nested : 0u;
            PF_ADD(FLARE_WAIT, book);
        }
        g_ld_gpu += book;
        g_gw_gpu += book;                  /* the governor's gw (never reset) */
    } else if (k == WL_VBL) {
        g_pw_wait += dt;                   /* limiter / vblank waits */
        pf_ps[PQ_VBL_WAIT] += dt;
    } else if (k == WL_LIM) {
        u32 slp = pf_cyc[PQ_PACE_WAIT] - wl_s0;   /* Sleep(1)s inside, already counted */
        g_pw_wait += dt;                   /* the whole limiter wait */
        book = dt >= slp ? dt - slp : 0u;  /* only the non-Sleep part joins PACE / the waits */
        pf_cyc[PQ_PACE_WAIT] += book;
    } else {                               /* WL_PACE: Sleep */
        pf_cyc[PQ_PACE_WAIT] += dt;
    }
    g_wait_all += book;
    g_wait_run += book;
    return 1;
}

/* ld_frame (from gpu_frame after every Present): the LOAD stats frame time. Overlays off:
 * keep the period sums empty. On: accumulate the Present-to-Present TSC, dropping a
 * period over ~1 s (load, pause). */
extern u8 pf_ov_lv, set_pstats;            /* pf_ov.c / ui_opts.c (asm: st_lv / set_pstats) */
static u32 ld_prev;
#if defined(TELEM) || defined(PLAYTEST)
u32 ld_dev_prev;                   /* stats page source table (61_stats, dev flavours) */
#endif
void ld_frame_c(void)
{
    u32 now, prev, dt;
    if (!(pf_ov_lv | set_pstats)) {
        pf_ps[PQ_OVL_CPU] = 0;
        g_ld_gpu = 0;
        pf_ps[PQ_VBL_WAIT] = 0;
        pf_ps[PQ_PACE_WAIT] = 0;
        ld_prev = 0;
#if defined(TELEM) || defined(PLAYTEST)
        ld_dev_prev = dev_total;           /* do not charge earlier dev work to the next readout */
#endif
        return;
    }
    now = wl_now();
    prev = ld_prev;
    ld_prev = now;
    if (!prev) return;
    dt = now - prev;
    if (dt > pf_tsc_us * 1000000u) return;
    g_ld_frame += dt;
    g_ld_n++;
}

/* ---- CPU levers (53_cpu_levers.asm) ------------------------------------------------------ */

/* particle thinning: 1 = create it, 0 = skip it as if the array were full. At gov_cs_ptl
 * 1..4 a deterministic pattern keeps 3/4, 1/2, 1/3, 1/4 (levels above 4 thin as 4). */
static u32 ptl_ctr, ptl_c3;
u32 ptl_skipped;
u32 ptl_keep_c(void)
{
    u32 lv = gov_cs_ptl, keep;
    if (!lv) return 1;
    ptl_ctr++;
    if (lv == 1u) keep = (ptl_ctr & 3u) != 3u;
    else if (lv == 2u) keep = !(ptl_ctr & 1u);
    else if (lv == 3u) {
        if (++ptl_c3 < 3u) keep = 0;
        else { ptl_c3 = 0; keep = 1; }
    } else keep = !(ptl_ctr & 3u);
    if (!keep) ptl_skipped++;
    return keep;
}

/* push-buffer index cache replay (div_hook): 1 = the draw was emitted as BEGIN / JUMP copy /
 * END, 0 = run the stock draw (also after mode 5's empty-copy JUMP). Pool allocation is owned
 * by occ_pbj.c via src/memory.c MEM_ZONE_LOW_DMA contract (#1206 Slice 3). */
u32 div_try_c(u32 type, u32 count, const u16 *indices)
{
    u32 *dev, call, *w;
    if (!pbc_on) return 0;
    call = pbj_pick(count, indices);
    if (!call) return 0;
    dev = *(u32 *volatile *)0x192390u;     /* the D3D device */
    if (pbc_on == 5u) {                    /* staged GPU test: JUMP to an empty copy, then stock */
        w = (u32 *)((u32 (WL_STD *)(u32 *, u32))0x188680u)(dev, 1);          /* MakeSpace(device, 1) */
        *w = call;
        dev[0] = (u32)(w + 1);
        pbj_commit((u32)(w + 1));
        return 0;
    }
    ((void (__attribute__((fastcall)) *)(u32 *, u32, u32))0x1873A0u)(dev, 0, dev[0x478u / 4u]);   /* PrepareForDraw (ECX = device, stdcall arg) */
    dev[0xCu / 4u] |= 0x800u;
    w = (u32 *)((u32 (WL_STD *)(u32 *, u32))0x188680u)(dev, 8);              /* MakeSpace(device, 8 dwords) */
    w[0] = 0x417FCu;                       /* BEGIN */
    w[1] = type;
    w[2] = call;                           /* JUMP to the recorded indices (their end JUMP returns to +12) */
    w[3] = 0x417FCu;                       /* END */
    w[4] = 0;
    dev[0] = (u32)(w + 5);
    pbj_commit((u32)(w + 3));
    if (dev[0xCu / 4u] & 0x1000u)          /* stock: dirty 0x1000 -> kick-off check */
        ((void (WL_STD *)(u32))0x188230u)(1);
    dev[0xCu / 4u] &= 0xFFFFE7FFu;
    return 1;
}

u32 g_pf_dist = 0x40u;                     /* index-copy prefetch distance (pf_loop; kept stock) */

/* node-matrix skip wrap (stdcall handle, as the stock call): pre says skip, else time the
 * real computation for post. EAX/ECX/EDX are the callee's to clobber, as at the call site. */
void WL_STD nmx_wrap_c(u32 handle)
{
    u32 t0;
    if (nmx_pre(handle)) return;
    t0 = wl_rt();
    ((void (WL_STD *)(u32))0x8DDF0u)(handle);
    nmx_post(handle, wl_rt() - t0);
}

/* particle update meter (stdcall dt): cycles to the governor's thinning-lever estimate */
void WL_STD ptl_upd_c(u32 dt)
{
    u32 t0 = wl_rt();
    ((void (WL_STD *)(u32))0x10E7A0u)(dt);
    gov_cyc_ptl += wl_rt() - t0;
}

/* inert-object wrap (ECX handle at the site; the stub passes it on the stack): 1 = skip the
 * update whole, 2 = run it then verify, 0 = run it. */
void obi_wrap_c(u32 handle)
{
    u32 r = obi_pre(handle);
    if (r == 1u) return;
    ((void (__attribute__((fastcall)) *)(u32))0x8FB70u)(handle);      /* object_update (ECX = handle) */
    if (r == 2u) obi_post();
}

/* AI perception / attachment wraps keep their asm glue (occ_xsave around the SSE pre-checks,
 * the stock call's own register contract); only the meter stamps move here. */
u32 aip_skip, att_skip, att_h;
static u32 aip_t0, att_t0;
void aip_begin_c(void) { aip_t0 = wl_rt(); }
void aip_end_c(void) { aip_post(wl_rt() - aip_t0); }
void att_begin_c(void) { att_t0 = wl_rt(); }
void att_end_c(void) { att_post(wl_rt() - att_t0); }

/* #1198: bounded idle-GPU recovery for CDevice_BlockOnFence spin loop (0x00188384). */
#include "gpu_bot.h"

static void bot_hw_mmio(u32 *put, u32 *get, u32 *pg)
{
    *put = *(const volatile u32 *)0xFD003240u; /* mmio-safe: #1198 >=5ms slow-path PFIFO PUT hang check */
    *get = *(const volatile u32 *)0xFD003244u; /* mmio-safe: #1198 >=5ms slow-path PFIFO GET hang check */
    *pg  = *(const volatile u32 *)0xFD400700u; /* mmio-safe: #1198 >=5ms slow-path PGRAPH_STATUS hang check */
}

static void bot_hw_kick(void)
{
    u32 c = *(const volatile u32 *)0x192390u;
#ifdef TELEM
    g_bot_kick++;
#endif
    __asm__ volatile ("call *%1" : "+c"(c) : "r"(0x188180u) : "eax", "edx", "memory");
}

void bot_spin_wait(const volatile u32 *ref_ptr, u32 cur_time, u32 diff_target)
{
    u32 broke = bot_spin_loop(ref_ptr, cur_time, diff_target, pf_tsc_us, wl_now, bot_hw_mmio, bot_hw_kick);
#ifdef TELEM
    if (broke) g_bot_break++;
#else
    (void)broke;
#endif
}

#ifdef TELEM
static u32 bot_dr_tstep, bot_dr_mstep, bot_dr_kicks;
static volatile u32 bot_dr_ref;
static u32 bot_dr_now(void)
{
    static const u32 ts[] = { 0u, 1000u, 6000u, 12000u, 18000u, 24000u, 34000u, 44000u, 56000u, 70000u };
    u32 s = bot_dr_tstep++;
    return (s < 10u ? ts[s] : 80000u) * 733u;
}
static void bot_dr_mmio(u32 *put, u32 *get, u32 *pg)
{
    u32 s = bot_dr_mstep++;
    if (s == 0u || s == 2u) { *put = 0x100u; *get = 0x080u; *pg = 1u; }
    else { *put = 0x100u; *get = 0x100u; *pg = 0u; }
}
static void bot_dr_kick(void) { bot_dr_kicks++; }
static void bot_drill_run(void)
{
    u32 r_norm, r_broke, p, g, pg;
    bot_dr_ref = 10u; bot_dr_tstep = 0u;
    r_norm = bot_spin_loop(&bot_dr_ref, 10u, 0u, 733u, bot_dr_now, bot_dr_mmio, bot_dr_kick);
    bot_dr_tstep = 0u; bot_dr_mstep = 0u; bot_dr_kicks = 0u; bot_dr_ref = 5u;
    r_broke = bot_spin_loop(&bot_dr_ref, 10u, 0u, 733u, bot_dr_now, bot_dr_mmio, bot_dr_kick);
    bot_hw_mmio(&p, &g, &pg);
    bot_hw_kick();
    bot_drill_res[0] = 1u;
    bot_drill_res[1] = r_norm;
    bot_drill_res[2] = r_broke;
    bot_drill_res[3] = bot_dr_kicks + ((p ^ g ^ pg) == 0xFFFFFFFFu ? 1u : 0u);
}
#endif

#pragma GCC pop_options

#ifndef H7_GOV_WAITS_HOSTTEST
/* #55 Wave 3A: retired src/asm/53_cpu_levers.asm (9.1 KB) into owning gov_waits.c.
 * C-owned 128-byte XMM save slot (movups matches 45_occ_glue.asm:occ_xsave, zero NASM dependency). */
static u8 __attribute__((used, aligned(16))) gw_xmm[128];

__asm__(
    ".text\n"
    ".globl gw_xsave\n"
    "gw_xsave:\n"
    "    movups %xmm0, gw_xmm+0\n"
    "    movups %xmm1, gw_xmm+16\n"
    "    movups %xmm2, gw_xmm+32\n"
    "    movups %xmm3, gw_xmm+48\n"
    "    movups %xmm4, gw_xmm+64\n"
    "    movups %xmm5, gw_xmm+80\n"
    "    movups %xmm6, gw_xmm+96\n"
    "    movups %xmm7, gw_xmm+112\n"
    "    ret\n"
    ".globl gw_xrest\n"
    "gw_xrest:\n"
    "    movups gw_xmm+0, %xmm0\n"
    "    movups gw_xmm+16, %xmm1\n"
    "    movups gw_xmm+32, %xmm2\n"
    "    movups gw_xmm+48, %xmm3\n"
    "    movups gw_xmm+64, %xmm4\n"
    "    movups gw_xmm+80, %xmm5\n"
    "    movups gw_xmm+96, %xmm6\n"
    "    movups gw_xmm+112, %xmm7\n"
    "    ret\n"

    ".globl ptl_new_wrap\n"
    "ptl_new_wrap:\n"
    "    pushl %eax\n"
    "    pushl %ecx\n"
    "    pushl %edx\n"
    "    call  ptl_keep_c\n"
    "    testl %eax, %eax\n"
    "    popl  %edx\n"
    "    popl  %ecx\n"
    "    popl  %eax\n"
    "    jz    1f\n"
    "    jmp   0x10E8B0\n"
    "1:  orl   $-1, %eax\n"
    "    ret\n"

    ".globl rm_lod_wrap\n"
    "rm_lod_wrap:\n"
    "    cmpl  $0x3F800000, gov_lod_k\n"
    "    je    0x0A26B0\n"
    "    flds  4(%esp)\n"
    "    fmuls gov_lod_k\n"
    "    fstps 4(%esp)\n"
    "    jmp   0x0A26B0\n"

    ".globl div_hook\n"
    "div_hook:\n"
    "    pushal\n"
    "    pushl 44(%esp)\n"
    "    pushl 44(%esp)\n"
    "    pushl 44(%esp)\n"
    "    call  div_try_c\n"
    "    addl  $12, %esp\n"
    "    testl %eax, %eax\n"
    "    popal\n"
    "    jnz   2f\n"
#ifdef OCC_HYB
    "    cmpw  $1, gp_gate\n"
    "    jne   1f\n"
    "    pushl 12(%esp)\n"
    "    pushl 12(%esp)\n"
    "    pushl 12(%esp)\n"
    "    call  1f\n"
    "    jmp   3f\n"
    "1:\n"
#endif
    "    pushl %ebp\n"
    "    movl  %esp, %ebp\n"
    "    subl  $8, %esp\n"
    "    jmp   0x1842D6\n"
    "2:\n"
#ifdef OCC_HYB
    "    cmpw  $1, gp_gate\n"
    "    jne   4f\n"
    "3:  pushfl\n"
    "    pushal\n"
    "    cld\n"
    "    call  gw_xsave\n"
    "    call  gp_draw_tick\n"
    "    call  gw_xrest\n"
    "    popal\n"
    "    popfl\n"
    "4:\n"
#endif
    "    ret   $12\n"

    ".globl dv_hook\n"
    "dv_hook:\n"
#ifdef OCC_HYB
    "    cmpw  $1, gp_gate\n"
    "    jne   5f\n"
    "    pushl 12(%esp)\n"
    "    pushl 12(%esp)\n"
    "    pushl 12(%esp)\n"
    "    call  5f\n"
    "    jmp   3b\n"
    "5:\n"
#endif
    "    pushl %ebx\n"
    "    movl  0x192390, %ebx\n"
    "    jmp   0x184237\n"

    ".globl pbj_getfix\n"
    "pbj_getfix:\n"
    "    pushl %ecx\n"
    "    pushl %edx\n"
    "    pushl %eax\n"
    "    call  pbj_gpos_at\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %ecx\n"
    "    ret\n"

    ".globl pf_loop\n"
    "pf_loop:\n"
    "    movl  g_pf_dist, %eax\n"
    "6:  prefetchnta (%esi,%eax)\n"
    "    prefetchnta 0x20(%esi,%eax)\n"
    "    movq  (%esi), %mm0\n"
    "    movq  8(%esi), %mm1\n"
    "    movq  0x10(%esi), %mm2\n"
    "    movq  0x18(%esi), %mm3\n"
    "    movq  0x20(%esi), %mm4\n"
    "    movq  0x28(%esi), %mm5\n"
    "    movq  0x30(%esi), %mm6\n"
    "    movq  0x38(%esi), %mm7\n"
    "    movntq %mm0, (%edi)\n"
    "    movntq %mm1, 8(%edi)\n"
    "    movntq %mm2, 0x10(%edi)\n"
    "    movntq %mm3, 0x18(%edi)\n"
    "    movntq %mm4, 0x20(%edi)\n"
    "    movntq %mm5, 0x28(%edi)\n"
    "    movntq %mm6, 0x30(%edi)\n"
    "    movntq %mm7, 0x38(%edi)\n"
    "    addl  $0x40, %esi\n"
    "    addl  $0x40, %edi\n"
    "    decl  %ecx\n"
    "    jnz   6b\n"
    "    jmp   0x184471\n"

    ".globl aip_wrap\n"
    "aip_wrap:\n"
    "    pushal\n"
    "    call  gw_xsave\n"
    "    pushl 36(%esp)\n"
    "    call  aip_pre\n"
    "    addl  $4, %esp\n"
    "    movl  %eax, aip_skip\n"
    "    call  gw_xrest\n"
    "    popal\n"
    "    cmpl  $0, aip_skip\n"
    "    jne   7f\n"
    "    call  aip_begin_c\n"
    "    pushl 4(%esp)\n"
    "    call  0x156770\n"
    "    pushal\n"
    "    call  aip_end_c\n"
    "    popal\n"
    "7:  ret   $4\n"

    ".globl att_wrap\n"
    "att_wrap:\n"
    "    movl  %eax, att_h\n"
    "    pushal\n"
    "    call  gw_xsave\n"
    "    pushl att_h\n"
    "    call  att_pre\n"
    "    addl  $4, %esp\n"
    "    movl  %eax, att_skip\n"
    "    call  gw_xrest\n"
    "    popal\n"
    "    cmpl  $0, att_skip\n"
    "    jne   8f\n"
    "    call  att_begin_c\n"
    "    movl  att_h, %eax\n"
    "    pushl 8(%esp)\n"
    "    pushl 8(%esp)\n"
    "    call  0x08D760\n"
    "    pushal\n"
    "    call  att_end_c\n"
    "    popal\n"
    "8:  ret   $8\n"

    ".globl obi_wrap\n"
    "obi_wrap:\n"
    "    pushl %ecx\n"
    "    pushl %ecx\n"
    "    call  obi_wrap_c\n"
    "    addl  $4, %esp\n"
    "    popl  %ecx\n"
    "    ret\n"

    /* #1321 (#55 Wave 3B): retired src/asm/47_waits_limiter.asm wait-booking trampolines. */
    ".globl ld_bot\n"
    "ld_bot:\n"
    "    pushl $0\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    pushl 8(%esp)\n"
    "    pushl 8(%esp)\n"
    "    call  9f\n"
    "    pushl %eax\n"
    "    pushl %edx\n"
    "    pushl $0\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %eax\n"
    "    ret   $8\n"
    "9:  pushl %ebp\n"
    "    pushl %esi\n"
    "    movl  0xC(%esp), %esi\n"
    "    jmp   0x1882D6\n"

    ".globl bot_spin_hook\n"
    "bot_spin_hook:\n"
    "    movl  (%edx), %ecx\n"
    "    movl  %edi, %esi\n"
    "    subl  %ecx, %esi\n"
    "    cmpl  %esi, %eax\n"
    "    jae   0x18838E\n"
    "    pushl %eax\n"
    "    pushl %edi\n"
    "    pushl %edx\n"
    "    call  bot_spin_wait\n"
    "    addl  $12, %esp\n"
    "    jmp   0x18838E\n"

    ".globl w3_spin\n"
    "w3_spin:\n"
    "    pushl %ecx\n"
    "    pushl $1\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    popl  %ecx\n"
    "10: call  0x187F50\n"
    "    movl  0x2518(%esi), %edx\n"
    "    movl  0x2B60(%esi), %eax\n"
    "    subl  %edx, %eax\n"
    "    cmpl  $2, %eax\n"
    "    jae   10b\n"
    "    pushl %ecx\n"
    "    pushl $1\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %ecx\n"
    "    jmp   0x1856AC\n"

    ".globl w10_spin\n"
    "w10_spin:\n"
    "    pushl $2\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    movl  $0x190, %ecx\n"
    "    jmp   0x188510\n"

    ".globl w10_end\n"
    "w10_end:\n"
    "    pushl %eax\n"
    "    pushl %edx\n"
    "    pushl $2\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %eax\n"
    "    movl  %esi, %ecx\n"
    "    call  0x188030\n"
    "    jmp   0x188560\n"

    ".globl ld_flare\n"
    "ld_flare:\n"
    "    pushl $3\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    call  0x063460\n"
    "    pushl %eax\n"
    "    pushl $3\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %eax\n"
    "    ret\n"

    ".globl ld_vbl\n"
    "ld_vbl:\n"
    "    pushl %eax\n"
    "    pushl %edx\n"
    "    pushl $4\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %eax\n"
    "    call  11f\n"
    "    pushl %eax\n"
    "    pushl %edx\n"
    "    pushl $4\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %eax\n"
    "    ret\n"
    "11: movl  0x192390, %eax\n"
    "    jmp   0x181175\n"

    ".globl ld_slp\n"
    "ld_slp:\n"
    "    pushl $6\n"
    "    call  wl_begin\n"
    "    addl  $4, %esp\n"
    "    pushl 4(%esp)\n"
    "    call  12f\n"
    "    pushl %eax\n"
    "    pushl %edx\n"
    "    pushl $6\n"
    "    call  wl_end\n"
    "    addl  $4, %esp\n"
    "    popl  %edx\n"
    "    popl  %eax\n"
    "    ret   $4\n"
    "12: pushl $0\n"
    "    pushl 8(%esp)\n"
    "    jmp   0x12EC1\n"
);
#endif
