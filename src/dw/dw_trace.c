/* dw_trace.c - the always-on trace rings of the dw arena (#659 design, #670 S1). TELEM and PLAYTEST builds only (release: none, D-arch-176). #included by occ.c after dv_mem.c.
 * Layout: dw.h (shared with tools/h7dump). Every feed is one claim of a slot (xadd on the ring's head, no lock prefix: the box has one CPU, so an interrupt cannot split the
 * instruction and an ISR / DPC feed gets its own slot) and a few stores of 4..8 words. No kernel call, no wait, no allocation, no disk, no NV2A read.
 * dw_base == 0 (the reservation was refused, or ini dw=0): every feed is a load and a return.
 * Cost (D-arch-170): every feed except dw_scope carries a dev-ledger scope (DEV_SCOPE), so its cost is booked as dev CPU and subtracted from the game's numbers like all dev
 * work; dw_scope is called from fr_enter / fr_exit, which are inside the ledger already. dw_boot meters both the full call and the raw stores (dw_arena.c).
 * SIMD: none. A record is 2..8 scalar stores into one cache line; MMX / SSE would cost an xsave and a state switch for 32 bytes. (The one bulk operation, the cold-boot clear, is in dw_arena.c.) */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("no-tree-vectorize")
u8 *dw_base;
u32 dw_st[8];
u32 dw_irql_fn;                                       /* KeGetCurrentIrql (export 103), resolved by dw_boot; 0 = unknown (the crumb records 0xFF) */
static u32 dw_wst[4], dw_wt0[4], dw_wd;               /* the wait stack (a wait can nest: ld_bot inside the GET spin): site, entry TSC, depth */

#define DW_W(off) (*(volatile u32 *)(dw_base + (off)))
static inline __attribute__((always_inline)) u32 dw_claim(u32 r)    /* the next record number of ring r (xadd without lock: atomic against interrupts on one CPU) */
{
    u32 one = 1;
    __asm__ volatile("xaddl %0,%1" : "+r"(one), "+m"(*(volatile u32 *)(dw_base + DW_C_RING_TAB + r * DW_RING_DESC + 12u)) :: "memory");
    return one;
}
static inline __attribute__((always_inline)) u32 *dw_rec(u32 r, u32 off, u32 nmask, u32 eshift)
{
    return (u32 *)(dw_base + off + ((dw_claim(r) & nmask) << eshift));
}

static inline __attribute__((always_inline)) void dw_scope_raw(u32 id)
{
    u32 *e = dw_rec(DW_R_SCOPE, DW_SCOPE_OFF, DW_SCOPE_N - 1u, 3);
    e[0] = rdtsc32(); e[1] = id;
}
u32 dw_scope_on;                                      /* PC poke (xbx poke dw_scope_on 01000000), default 0: the scope ring is fed only while this is 1 (it costs ~0.6 ms / frame in telem, #670 review) */
void dw_scope(u32 id) { if (!dw_base || !dw_scope_on) return; dw_scope_raw(id); }

static inline __attribute__((always_inline)) void dw_gpu_raw(u32 kind, u32 pres, u32 flips, u32 cur, u32 a, u32 b, u32 c)
{
    u32 *e = dw_rec(DW_R_GPU, DW_GPU_OFF, DW_GPU_N - 1u, 5);
    e[0] = rdtsc32(); e[1] = kind; e[2] = pres; e[3] = flips; e[4] = cur; e[5] = a; e[6] = b; e[7] = c;
}
void dw_gpu(u32 kind, u32 a, u32 b, u32 c)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_gpu_raw(kind, DW_W(DW_C_HB_PRESENT), 0, 0, a, b, c);
}
/* the CDevice_KickOff hook (asm dw_kick_hook, ECX = the device): the device's own counters, as the wait loops read them (dev+0x2B60 presents issued, dev+0x2518 flips done)
 * and the push cursor KickOff itself reads (dev+0 or, with flag 4 in dev+0xC, dev+0x400) */
void dw_kick(u32 dev)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_gpu_raw(DW_GK_KICK, *(volatile u32 *)(dev + 0x2B60u), *(volatile u32 *)(dev + 0x2518u),
               *(volatile u32 *)(dev + ((*(volatile u8 *)(dev + 0xCu) & 4u) ? 0x400u : 0u)), dev, DW_W(DW_C_HB_PRESENT), 0);
}

static inline __attribute__((always_inline)) void dw_wait_raw(u32 site, u32 dir)
{
    u32 *e = dw_rec(DW_R_WAIT, DW_WAIT_OFF, DW_WAIT_N - 1u, 4), t = rdtsc32(), n = 0;
    if (dir == 1u) {
        if (dw_wd < 4u) { dw_wst[dw_wd] = site; dw_wt0[dw_wd] = t; }
        dw_wd++;
        DW_W(DW_C_WAIT_CUR) = site; DW_W(DW_C_WAIT_T0) = t;
    } else if (dw_wd) {
        dw_wd--;
        if (dw_wd < 4u) n = t - dw_wt0[dw_wd];
        if (dw_wd && dw_wd <= 4u) { DW_W(DW_C_WAIT_CUR) = dw_wst[dw_wd - 1u]; DW_W(DW_C_WAIT_T0) = dw_wt0[dw_wd - 1u]; }
        else { DW_W(DW_C_WAIT_CUR) = 0; DW_W(DW_C_WAIT_T0) = 0; }
    }
    e[0] = t; e[1] = site; e[2] = dir; e[3] = n;
}
void dw_wait(u32 site, u32 dir)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_wait_raw(site, dir);
}

static inline __attribute__((always_inline)) void dw_crumb_raw(u32 code, u32 v1, u32 v2)
{
    u32 *e = dw_rec(DW_R_CRUMB, DW_CRUMB_OFF, DW_CRUMB_N - 1u, 5), fl;
    __asm__ volatile("pushfl; popl %0" : "=r"(fl));
    e[0] = rdtsc32(); e[1] = *(volatile u32 *)0x1F8C70u; e[2] = code; e[3] = v1; e[4] = v2; e[5] = fl;
    e[6] = dw_irql_fn ? ((u32 (__attribute__((stdcall)) *)(void))dw_irql_fn)() & 0xFFu : 0xFFu; e[7] = 0;
}
void dw_crumb(u32 code, u32 v1, u32 v2)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_crumb_raw(code, v1, v2);
}

static inline __attribute__((always_inline)) void dw_frame_raw(u32 frame_us, u32 cpu_us, u32 gpu_us)
{
    u32 hb = DW_W(DW_C_HB_PRESENT) + 1u;
    u32 *e = dw_rec(DW_R_FRAME, DW_FRAME_OFF, DW_FRAME_N - 1u, 5);
    DW_W(DW_C_HB_PRESENT) = hb;
    e[0] = rdtsc32(); e[1] = hb; e[2] = frame_us; e[3] = cpu_us; e[4] = gpu_us; e[5] = hb; e[6] = 0; e[7] = 0;
    dw_gpu_raw(DW_GK_PRESENT, hb, 0, 0, frame_us, gpu_us, 0);
}
void dw_frame(u32 frame_us, u32 cpu_us, u32 gpu_us)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_frame_raw(frame_us, cpu_us, gpu_us);
    dw_tick();                                            /* S2 (#671): the streak reset and the drills (dw_fire.c) */
    dwi_frame();                                          /* S13 (#682): the state sample of this frame (dw_input.c; two loads while off) */
    dw_snap_tick(frame_us);                             /* S12 (#681): the rolling snapshot's request / drip (dw_snap.c; one load while off) */
}

static inline __attribute__((always_inline)) void dw_fop_raw(u32 op, u32 dir, u32 arg, u32 status)
{
    u32 *e = dw_rec(DW_R_FOP, DW_FOP_OFF, DW_FOP_N - 1u, 5);
    e[0] = rdtsc32(); e[1] = op; e[2] = dir; e[3] = arg; e[4] = status; e[5] = fx_busy; e[6] = *(volatile u32 *)0x1F8C70u; e[7] = 0;
}
void dw_fop(u32 op, u32 dir, u32 arg, u32 status)
{
    if (!dw_base) return;
    DEV_SCOPE();
    dw_fop_raw(op, dir, arg, status);
}
#pragma GCC pop_options
#endif
