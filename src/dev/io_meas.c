/* io_meas.c - #791 (finding R1 of #790): the MEASURING BUILD of the disk reading threads' waiting time, with a switch. DETCTR builds only
 * (h7 build TAGcdev --flavour dev --det-ctr; #included by telem.c): a normal dev, playtest or release build has none of it (D-proc-236).
 * No asm lines, no kernel patch (D-arch-253). The patches are written at run time as psub.c does (interrupts off, CR0.WP cleared, stock bytes
 * read and matched first, read back); each site has its row in re/names.tsv (iom_site_*).
 *
 * Measurement (poke iom_cmd = 1 arms, 2 puts the bytes back): XAPI ReadFile 0x14E5D (stdcall 5: handle, buffer, bytes, &read, overlapped; the
 * stock body issues NtReadFile and, when it answers STATUS_PENDING and there is no overlapped, waits for it, so the wait is inside). The first 6
 * bytes (55 8B EC 83 EC 10 = push ebp; mov ebp,esp; sub esp,0x10) become JMP iom_wrap + NOP; iom_orig replays them and jumps to 0x14E63.
 * The clock is the ACPI power-management timer, I/O port 0x8008, 3,579,545 Hz, read as 24 bits (a read of 4.6 s or more is wrong and lands in
 * the last bucket); the TSC sum beside it checks the rate and shows what a CPU clock would have said. Each call is booked to a class by the
 * calling thread (KTHREAD found through ObReferenceObjectByHandle with the thread handles the game keeps, refreshed in iom_tick):
 *   0 video   the Bink timer threads (create 0x1B9CC0, entry 0x1B9C50; objects at 0x3ACDA0 and 0x3ACD9C, thread handle at +0xC)
 *   1 map     the map streaming thread (create 0x34F90, entry 0x34CF0; handle at [[0x1F7328] + 0x95C])
 *   2 zcopy   the Z: cache copy worker (create 0x33C90, entry 0x33AF0; handle at 0x2E2D0C)
 *   3 game    the game thread (the one that runs iom_tick)
 *   4 other   any other thread, or a thread that could not be resolved
 * Block iom_blk (u32 words, `xbx peek iom_blk:464`): header words 0..15, then per class 20 words from word 16 + 20 * class:
 *   +0 n, +1 max (pm ticks), +2/+3 bytes lo/hi (the bytes read, else the bytes asked), +4/+5 sum pm ticks lo/hi, +6/+7 sum TSC cycles lo/hi,
 *   +8..+18 histogram: under 0.5, 1, 2, 4, 8, 12, 16, 20, 24, 40 ms, more (pm ticks 1790 3580 7159 14318 28636 42955 57273 71591 85909 143182), +19 spare.
 * Header: 0 version (1), 1 switch applied, 2 pm rate (3579545), 3 read hook state (0 out, 1 armed, 0xE.. a site did not match, nothing written,
 * 0xF.. read-back failed), 4 switch patch state (same codes), 5 clears, 6 calls with an overlapped pointer, 7 calls that returned 0, 8 ticks,
 * 9 iom_yield calls that yielded, 10 iom_yield calls that kept Sleep (a Z: copy runs), 11 iom_bw calls, 12 thread handles resolved at the
 * last refresh (bit per thread), 13 SetThreadPriority calls made, 14 last priority error (thread index + 1), 15 spare.
 * Switch (poke iom_sw, applied by iom_tick on the game thread, once per frame): 0 stock; bit 0 (1) one priority step more for the reading
 * threads (Bink timer threads, map streaming thread, Z: copy worker: stock + 1, the stock being 0, or 1 for the map thread while the game
 * itself has raised it, byte [[0x1F7328] + 0x988]); bit 1 (2) the waiting loops give way: the limiter 0xBB060 (inner loop 0xBB0D4) calls
 * SwitchToThread 0x12AA3 each pass instead of nothing (while a Z: copy runs, byte 0x2E2CE0, it keeps the stock Sleep(1)) and the video
 * wait 0x2C953 (BinkWait 0x1B7F30 in a loop with no pause) yields before each BinkWait; 3 both. Back to 0: every priority is set to its stock
 * value and every patched byte is put back and read back (state words say if not). */
#define IOM_NC   5u
#define IOM_CW   20u                       /* words per class */
#define IOM_H0   16u                       /* first class word */
#define IOM_W    (IOM_H0 + IOM_NC * IOM_CW)
#define IOM_NB   11u
#define IOM_PM   0x8008u                   /* ACPI PM timer port */
#define IOM_PMMASK 0xFFFFFFu

typedef u32 (__attribute__((stdcall)) *iom_rf_t)(u32, void *, u32, u32 *, void *);
typedef u32 (__attribute__((stdcall)) *iom_f1_t)(u32);
typedef u32 (__attribute__((stdcall)) *iom_f2_t)(u32, u32);
typedef u32 (__attribute__((stdcall)) *iom_f0_t)(void);

u32 iom_blk[IOM_W];
u32 iom_cmd, iom_sw, iom_clr;
static u32 iom_th[5];                      /* KTHREAD of: Bink A, Bink B, map, zcopy, game */
static u32 iom_cur;                        /* the switch as applied */
static signed char iom_pr[4] = { -1, -1, -1, -1 }; /* last priority set per reader: Bink A, Bink B, map, zcopy (-1 = not touched by us) */
static const u32 iom_thr[IOM_NB - 1u] = { 1790u, 3580u, 7159u, 14318u, 28636u, 42955u, 57273u, 71591u, 85909u, 143182u };

static inline u32 iom_pm(void) { u32 v; __asm__ volatile("inl %%dx, %0" : "=a"(v) : "d"(IOM_PM)); return v & IOM_PMMASK; }
static void iom_add64(u32 *p, u32 v) { u32 lo = p[0] + v; p[1] += lo < v; p[0] = lo; }

/* the thread behind a handle (the game's own SetThreadPriority 0x129D5 does ObReferenceObjectByHandle(h, ObThreadObjectType, &o) through the
 * thunks 0x1D6630 / 0x1D6634, KeSetBasePriorityThread 0x1D662C, ObfDereferenceObject 0x1D6628 (fastcall); -2 = the calling thread). 0 = none. */
static u32 iom_kth(u32 h)
{
    u32 o = 0;
    s32 st;
    if (!h) return 0;
    st = ((s32 (__attribute__((stdcall)) *)(u32, u32, u32 *))*(volatile u32 *)0x1D6630u)(h, *(volatile u32 *)0x1D6634u, &o);
    if (st < 0 || !o) return 0;
    ((void (__attribute__((fastcall)) *)(u32))*(volatile u32 *)0x1D6628u)(o);
    return o;
}

/* ---- the read hook ---- */
__attribute__((naked, used)) static void iom_orig(void)                /* the displaced first 3 instructions of 0x14E5D, then on into its body */
{
    __asm__("pushl %ebp\n\t"
            "movl %esp, %ebp\n\t"
            "subl $0x10, %esp\n\t"
            "pushl $0x14E63\n\t"
            "ret");
}
__attribute__((used, noinline)) u32 __attribute__((stdcall)) iom_wrap(u32 h, void *buf, u32 n, u32 *pread, void *ovl)
{
    u32 cur = iom_kth(0xFFFFFFFEu), cls = 4u, i, t0, c0, d, c1, r, b, f, bin;
    u32 *k;
    for (i = 0; i < 5u; i++) if (cur && iom_th[i] == cur) { cls = i < 2u ? 0u : i - 1u; break; }
    c0 = rdtsc32(); t0 = iom_pm();
    r = ((iom_rf_t)iom_orig)(h, buf, n, pread, ovl);
    d = (iom_pm() - t0) & IOM_PMMASK; c1 = rdtsc32() - c0;
    b = (r && pread && !ovl) ? *pread : n;
    for (bin = 0; bin < IOM_NB - 1u && d >= iom_thr[bin]; bin++) {}
    k = iom_blk + IOM_H0 + cls * IOM_CW;
    f = dev_lock();
    k[0]++; if (d > k[1]) k[1] = d;
    iom_add64(k + 2, b); iom_add64(k + 4, d); iom_add64(k + 6, c1);
    k[8 + bin]++;
    if (ovl) iom_blk[6]++;
    if (!r) iom_blk[7]++;
    dev_unlock(f);
    return r;
}

/* ---- the waiting loops that give way (switch bit 1) ---- */
__attribute__((used, noinline)) u32 __attribute__((stdcall)) iom_yield(u32 ms)    /* replaces the Sleep(1) call of the limiter loop 0xBB0DA */
{
    if (*(volatile u8 *)0x2E2CE0u) { iom_blk[10]++; ((iom_f1_t)0x12EBBu)(ms); }   /* a Z: copy runs: the stock Sleep(1) */
    else { iom_blk[9]++; ((iom_f0_t)0x12AA3u)(); }                                /* SwitchToThread: back at once when nobody is ready */
    return 0;
}
__attribute__((used, noinline)) u32 __attribute__((stdcall)) iom_bw(u32 bink)     /* replaces the BinkWait call of the video wait loop 0x2C959 */
{
    iom_blk[11]++;
    ((iom_f0_t)0x12AA3u)();
    return ((iom_f1_t)0x1B7F30u)(bink);
}

/* ---- run-time patches ---- */
struct iom_patch { u32 va, len, stock, mod; };
#define IOM_NP 3
static void iom_sites(struct iom_patch *p)                         /* the yield sites of switch bit 1 (the read hook is 6 bytes, iom_hook) */
{
    p[0].va = 0xBB0D6u; p[0].len = 2; p[0].stock = 0x0774u; p[0].mod = 0x9090u;                       /* je skip -> nop nop */
    p[1].va = 0xBB0DBu; p[1].len = 4; p[1].stock = 0x12EBBu - 0xBB0DFu; p[1].mod = (u32)iom_yield - 0xBB0DFu;
    p[2].va = 0x2C95Au; p[2].len = 4; p[2].stock = 0x1B7F30u - 0x2C95Eu; p[2].mod = (u32)iom_bw - 0x2C95Eu;
}
static void iom_wr(u32 va, u32 len, u32 v)
{
    if (len == 2) *(volatile u16 *)va = (u16)v;
    else *(volatile u32 *)va = v;
}
static u32 iom_rd(u32 va, u32 len) { return len == 2 ? *(volatile u16 *)va : *(volatile u32 *)va; }
static void iom_write(const struct iom_patch *p, u32 n, u32 to_mod)
{
    u32 i, cr0, fl;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < n; i++) iom_wr(p[i].va, p[i].len, to_mod ? p[i].mod : p[i].stock);
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
}
static void iom_hook(u32 want)                                     /* the read hook in (1) or out (0): 0x14E5D = E9 rel32 90 | 55 8B EC 83 EC 10 */
{
    volatile u8 *a = (volatile u8 *)0x14E5Du;
    static const u8 stock[6] = { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x10 };
    u8 mod[6];
    u32 i, cr0, fl, rel = (u32)iom_wrap - 0x14E62u, ok;
    mod[0] = 0xE9; mod[1] = (u8)rel; mod[2] = (u8)(rel >> 8); mod[3] = (u8)(rel >> 16); mod[4] = (u8)(rel >> 24); mod[5] = 0x90;
    if ((iom_blk[3] == 1u) == want) return;
    if (iom_blk[3] > 1u) iom_blk[3] = 0;
    if (!tl_readable(0x14E5Du, 6)) { iom_blk[3] = 0xE0000001u; return; }
    for (i = 0, ok = 1; i < 6; i++) if (a[i] != (want ? stock[i] : mod[i])) ok = 0;
    if (!ok) { iom_blk[3] = 0xE0000002u; return; }
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 6; i++) a[i] = want ? mod[i] : stock[i];
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    for (i = 0, ok = 1; i < 6; i++) if (a[i] != (want ? mod[i] : stock[i])) ok = 0;
    iom_blk[3] = ok ? want : 0xF0000001u;
}
static void iom_yield_sites(u32 want)                              /* switch bit 1 */
{
    struct iom_patch p[IOM_NP];
    u32 i, ok = 1;
    iom_sites(p);
    if ((iom_blk[4] == 1u) == want) return;
    if (iom_blk[4] > 1u) iom_blk[4] = 0;
    for (i = 0; i < IOM_NP; i++) if (!tl_readable(p[i].va, p[i].len) || iom_rd(p[i].va, p[i].len) != (want ? p[i].stock : p[i].mod)) { iom_blk[4] = 0xE0000000u | (i + 1u); return; }
    iom_write(p, IOM_NP, want);
    for (i = 0; i < IOM_NP; i++) if (iom_rd(p[i].va, p[i].len) != (want ? p[i].mod : p[i].stock)) ok = 0;
    iom_blk[4] = ok ? want : 0xF0000000u;
}

/* ---- thread handles, priorities (switch bit 0) ---- */
static u32 iom_handle(u32 i, s32 *stock)                            /* the handle and the stock priority of reader i (0 Bink A, 1 Bink B, 2 map, 3 zcopy); 0 = not there */
{
    u32 o, ctx;
    *stock = 0;
    if (i < 2u) {
        o = *(volatile u32 *)(i ? 0x3ACD9Cu : 0x3ACDA0u);
        return o && tl_readable(o, 0x10) ? *(volatile u32 *)(o + 0xCu) : 0;
    }
    if (i == 2u) {
        ctx = *(volatile u32 *)0x1F7328u;
        if (!ctx || !tl_readable(ctx, 0x990)) return 0;
        *stock = *(volatile u8 *)(ctx + 0x988u) ? 1 : 0;           /* the game raises it while it loads (0x344B0, 0x1092F0) */
        return *(volatile u32 *)(ctx + 0x95Cu);
    }
    return *(volatile u32 *)0x2E2D0Cu;
}
static void iom_refresh(void)
{
    u32 i, bits = 0;
    s32 st;
    iom_th[4] = iom_kth(0xFFFFFFFEu);
    for (i = 0; i < 4u; i++) { iom_th[i] = iom_kth(iom_handle(i, &st)); if (iom_th[i]) bits |= 1u << i; }
    if (iom_th[4]) bits |= 16u;
    iom_blk[12] = bits;
}
static void iom_prio(u32 on)
{
    u32 i, h;
    s32 st, want;
    for (i = 0; i < 4u; i++) {
        h = iom_handle(i, &st);
        if (!h) continue;
        want = on ? st + 1 : st;
        if (!on && iom_pr[i] < 0) continue;                         /* never touched: nothing to give back */
        if (((iom_f2_t)0x129D5u)(h, (u32)want)) { iom_pr[i] = (signed char)want; iom_blk[13]++; }
        else iom_blk[14] = i + 1u;
        if (!on) iom_pr[i] = -1;
    }
}

static void iom_clear(void)
{
    u32 i, n = iom_blk[5] + 1u;
    iom_clr = 0;
    for (i = 6u; i < 8u; i++) iom_blk[i] = 0;
    for (i = 9u; i < 12u; i++) iom_blk[i] = 0;
    for (i = IOM_H0; i < IOM_W; i++) iom_blk[i] = 0;
    iom_blk[5] = n;
}
void iom_tick(void)                                                 /* once per Present, on the game thread (telem_net_tick) */
{
    u32 sw = iom_sw & 3u, cmd = iom_cmd;
    iom_blk[0] = 1; iom_blk[2] = 3579545u; iom_blk[8]++;
    if (cmd) { iom_cmd = 0; if (cmd == 1u) iom_hook(1); else if (cmd == 2u) iom_hook(0); }
    if (iom_clr) iom_clear();
    if (!(iom_blk[8] & 7u) || cmd) iom_refresh();
    if ((sw & 2u) != (iom_cur & 2u)) iom_yield_sites((sw >> 1) & 1u);
    if ((sw & 1u) != (iom_cur & 1u) || ((sw & 1u) && !(iom_blk[8] & 15u))) iom_prio(sw & 1u);
    iom_cur = (sw & 1u) | (iom_blk[4] == 1u ? 2u : 0u); iom_blk[1] = iom_cur;   /* what is in force (a refused patch shows in word 4 and is tried again) */
}
