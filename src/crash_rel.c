/* crash_rel.c - release (no TELEM, no PLAYTEST): a kernel stop ends in a cold reboot, never in a halt (#290, D-arch-78, parent #166).
 * #included by occ.c before fsx.c in the release flavour only; the dev flavours have their own hooks (telem.c tl_kbc_arm, playtest.c pt_kbc_arm).
 *
 * The retail KeBugCheckEx (export 96) and KeBugCheck (95) halt the CPU with interrupts off, so a stop locks the box until a power cycle.
 * rc_arm patches both exports once per boot (the first 6 bytes become push rc_reset; ret: interrupts off, CR0.WP clear around the stores)
 * and rc_reset writes the caches back and asks the SMC for the reset by polling the SMBus host (smc_reset_polled's sequence in
 * 10_core_hooks.asm, in C: the asm label is not reachable from C and no asm line may be added, D-arch-18), 0xCF9 as the last resort.
 * Cost: nothing per frame (the patch is applied once, from fx_ini_load); no record is kept here. Needs no D: path.
 * RCTEST_STOP / RCTEST_EXC (never in a shipped build: the H720_RCTEST environment switch of h720-build adds them): rc_test_frame
 * forces a kernel stop (KeBugCheckEx through its export) or an exception (a write to page 0) after RC_TEST_FRAME frames, for the hardware proof. */
#pragma GCC push_options
#pragma GCC optimize("Os")                 /* cold code (one use per boot, or at a stop): size over speed */
#define RC_EXPORT_STOP 96u                 /* KeBugCheckEx */
#define RC_EXPORT_STOP2 95u                /* KeBugCheck */
#ifndef RCTEST_FRAMES
#define RCTEST_FRAMES 900
#endif
#define RC_TEST_FRAME ((u32)RCTEST_FRAMES)  /* test builds: frames before the forced stop (menus up, the patch long armed; H720_RCTEST=kind:FRAMES) */

static inline void rc_outb(u16 p, u8 v) { __asm__ volatile("outb %0, %1" :: "a"(v), "Nd"(p)); }
static inline u8 rc_inb(u16 p) { u8 v; __asm__ volatile("inb %1, %0" : "=a"(v) : "Nd"(p)); return v; }
static inline u16 rc_inw(u16 p) { u16 v; __asm__ volatile("inw %1, %0" : "=a"(v) : "Nd"(p)); return v; }

/* the patched exports' target: never back to the kernel. SMC reset by polled SMBus (address 0x20, register 2, value 1), bounded waits */
static void __attribute__((noreturn, noinline)) rc_reset(void)
{
    u32 n; u8 s = 0;
    __asm__ volatile("cli\n\twbinvd" ::: "memory");
    for (n = 0x20000u; n && (rc_inw(0xC000) & 0x0800u); n--) { }       /* a kernel transfer still running: wait for idle */
    __asm__ volatile("outw %0, %1" :: "a"((u16)0xFFFF), "Nd"((u16)0xC000));   /* clear every status / error bit */
    rc_outb(0xC004, 0x20); rc_outb(0xC008, 0x02); rc_outb(0xC006, 0x01); rc_outb(0xC002, 0x1A);
    for (n = 0x100000u; n; n--) { s = rc_inb(0xC000); if (s & 0x36) break; }
    if (n && !(s & 0x24)) for (n = 0x40000000u; n; n--) __asm__ volatile("");   /* taken: the SMC resets the box within ms */
    rc_outb(0xCF9, 0x0E);
    for (;;) __asm__ volatile("cli\n\thlt");
}

static __attribute__((noinline)) void rc_patch(u8 *f)   /* push rc_reset; ret over the first 6 bytes */
{
    __asm__ volatile("pushfl; cli; movl %%cr0, %%edx; movl %%edx, %%ecx; andl $0xFFFEFFFF, %%ecx; movl %%ecx, %%cr0\n\t"
                     "movl %0, 1(%1); movb $0xC3, 5(%1); movb $0x68, (%1)\n\t"
                     "movl %%edx, %%cr0; popfl"
                     :: "r"((u32)rc_reset), "r"(f) : "eax", "ecx", "edx", "memory", "cc");
}

static u8 *rc_export(u32 ord)                       /* the kernel's export by ordinal (PE export table at 0x80010000), 0 when absent */
{
    u32 b = 0x80010000u, nt = *(u32 *)(b + 0x3Cu), ed, first, cnt, rva;
    if (!nt || nt > 0x1000u) return 0;
    ed = *(u32 *)(b + nt + 0x78u); if (!ed) return 0;
    first = *(u32 *)(b + ed + 0x10u); cnt = *(u32 *)(b + ed + 0x14u);
    if (ord < first || ord - first >= cnt) return 0;
    rva = ((u32 *)(b + *(u32 *)(b + ed + 0x1Cu)))[ord - first];
    return rva ? (u8 *)(b + rva) : 0;
}

void rc_arm(void)                                   /* once per boot (fx_ini_load) */
{
    u8 *a = rc_export(RC_EXPORT_STOP), *k = rc_export(RC_EXPORT_STOP2);
    if (!a || !k) return;                           /* a missing export: leave the stock halt rather than patch half */
    if (*a != 0x68u) rc_patch(a);
    if (*k != 0x68u) rc_patch(k);
}

#if defined(RCTEST_STOP) || defined(RCTEST_EXC)
void rc_test_frame(void)                            /* every frame, test builds only */
{
    static u32 n;
    if (++n != RC_TEST_FRAME) return;
#ifdef RCTEST_STOP
    ((void (__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))rc_export(RC_EXPORT_STOP))(0x290u, 1u, 2u, 3u, 4u);
#else
    *(volatile u32 *)0 = 0x290u;                    /* an access violation in the game thread */
#endif
}
#endif
#pragma GCC pop_options
