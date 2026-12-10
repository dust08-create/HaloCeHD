/* pt_crash.c - the playtest flavour's kernel-stop record (#323, D-arch-91 / D-arch-92; parent #166, builds on #261).
 * #included by playtest.c in the playtest flavour only (PLAYTEST without TELEM: the telem set has telem.c tl_kbc_arm, the release has crash_rel.c, which keeps no record, D-arch-89 / D-arch-90).
 *
 * The retail KeBugCheckEx (export 96) and KeBugCheck (95) halt the CPU with interrupts off. From frame 600 (pt_frame -> pt_kbc_arm: menus / game up; a patch at kernel_init came up
 * with no video) both start with push pc_stop_ex / pc_stop_bc; ret (6 bytes, interrupts off, CR0.WP clear around the stores). A stop captures its code, four parameters, the
 * caller and 32 stack words into one reserved physical page (magic last, CRC-32), then runs pt_kbc_reset as before: cli, wbinvd, the polled SMC reset (hg_reset), cold reboot.
 * The page is one MmAllocateContiguousMemoryEx page reserved at the same frame over telem's candidate list (kbc_phys[]: 96 / 112 / 80 / 63 MB). A playtest console may be a 128 MB
 * box (owner D-arch-92: "No playtest can be for 128mb"), so, unlike the release, the page may sit above 64 MB. The allocator returns the same physical page with the previous boot's
 * bytes, which survive the SMC reset. A stop before frame 600 finds both exports unpatched: the stock halt of #261, no record, no reset (not a regression).
 * The next playtest boot, right after reserving the page, writes a valid record as D:\crashes\crash0001.txt / crash0002.txt (two fixed slots, the oldest replaced; the first line holds
 * its sequence number) through crash0000.tmp + rename, only when the volume keeps 64 MiB free, then clears the page. Why this folder and not D:\crash.log (telem's append-only log): the
 * writer is the one proven on hardware (job 321-b) and on the emulator volume with every failure (full disk, rename, locked file, folder limit); it can never grow past two reports, and a
 * bad write leaves no partial report. Names are 8.3-style ASCII, far under the 42-character FATX limit.
 * RCTEST_STOP / RCTEST_EXC (never a shipped build: the H720_RCTEST environment switch of h720-build): rc_test_frame forces a stop or an exception after RCTEST_FRAMES frames. */
#pragma GCC push_options
#pragma GCC optimize("Os")                 /* cold code (one use per boot, or at a stop): size over speed */
#ifndef RCTEST_FRAMES
#define RCTEST_FRAMES 900
#endif
extern u32 hg_reset;                       /* hang.c: the asm smc_reset_polled's address (set by hg_boot at ini_load) */
u32 pt_kbc_n;                              /* armed flag (bit 31) | exports patched */
void __attribute__((naked, noreturn)) pt_kbc_reset(void)   /* never back to the kernel, whose stop halts with IF=0 */
{
    __asm__("cli\n\twbinvd\n\tjmp *hg_reset");   /* basic asm (a naked function allows nothing else): the caches reach DRAM; the polled SMC reset through hang.c's hg_reset, 0xCF9 as its last resort */
}
static __attribute__((noinline)) void pt_kbc_patch(u8 *f, u32 to)   /* push to; ret over the first 6 bytes (tl_kbc_patch's sequence, one asm block) */
{
    __asm__ volatile("pushfl; cli; movl %%cr0, %%edx; movl %%edx, %%ecx; andl $0xFFFEFFFF, %%ecx; movl %%ecx, %%cr0\n\t"
                     "movl %0, 1(%1); movb $0xC3, 5(%1); movb $0x68, (%1)\n\t"
                     "movl %%edx, %%cr0; popfl"
                     :: "r"(to), "r"(f) : "eax", "ecx", "edx", "memory", "cc");
}
static u8 *pc_export(u32 ord) { void *p = kx_export(ord); return (u32)p == 0x80010000u ? 0 : (u8 *)p; }   /* helpers.h; an absent export has RVA 0 (telem.c fr_kimport); the ordinals used here (95 96 181) are in every kernel's range */

#define PC_MAGIC 0x32333350u               /* 'P323' */
#define PC_WORDS 40u                       /* which, code, p1..p4, caller, words kept, 32 stack words from the stop's return address up */
static const u32 pc_phys[4] = { 0x06000000u, 0x07000000u, 0x05000000u, 0x03F00000u };   /* telem's kbc_phys[] */
static u32 *pc_pg;                         /* the record page: [0] magic (written last), [1] bytes, [2] CRC-32, [3] unused, then the words */
static u32 pc_nest;

static void __attribute__((noinline)) pc_save(u32 which, u32 caller, const u32 *a)   /* interrupts off, a stop: copy into the page */
{
    u32 *d = pc_pg + 4, i, n;
    if (!pc_pg || pc_nest++) return;
    pc_pg[0] = 0;
    n = (0x1000u - ((u32)a & 0xFFFu)) / 4u;                                  /* the parameters stay on the stack's page: KeBugCheck has one, the reads past it are zero */
    d[0] = which; for (i = 0; i < 5u; i++) d[1 + i] = i < n ? a[i] : 0u;
    d[6] = caller; n = (0x1000u - ((u32)(a - 1) & 0xFFFu)) / 4u; if (n > 32u) n = 32u;   /* never past the page of the stack pointer: that one is mapped */
    d[7] = n; for (i = 0; i < 32u; i++) d[8 + i] = i < n ? a[i - 1] : 0u;
    pc_pg[1] = PC_WORDS * 4u; pc_pg[2] = fx_crc((const u8 *)d, PC_WORDS * 4u); pc_pg[0] = PC_MAGIC;
}
/* the patched exports land here with the retail layout: return address, code, p1..p4 */
static void __attribute__((noreturn, noinline)) pc_stop_ex(u32 code, u32 p1, u32 p2, u32 p3, u32 p4) { __asm__ volatile("cli" ::: "memory"); pc_save(0, (u32)__builtin_return_address(0), &code); pt_kbc_reset(); }
static void __attribute__((noreturn, noinline)) pc_stop_bc(u32 code) { __asm__ volatile("cli" ::: "memory"); pc_save(1, (u32)__builtin_return_address(0), &code); pt_kbc_reset(); }

/* the record in the page is valid: format it into the page's upper 3 KB and write it (see the header); every step may fail: 1 = the report is on D:, 0 = it is not
 * (the caller keeps the page for the next boot). The two-slot writer (folder, free-space floor, slot choice, temp + rename) is hang.c's hg_rep_write since #594: the hang
 * record uses it too. The text is the same: "P323 SEQ=n", then the body from t + 17. */
static u32 pc_write(void)
{
    u8 *t = (u8 *)pc_pg + 0x400, *d = t + 17; u32 i;
    const u32 *w = pc_pg + 4;
    d = hg_s(d, w[0] ? "\r\nKeBugCheck" : "\r\nKeBugCheckEx");
    d = hg_h(d, " code=", w[1]); d = hg_h(d, " p1=", w[2]); d = hg_h(d, " p2=", w[3]); d = hg_h(d, " p3=", w[4]); d = hg_h(d, " p4=", w[5]);
    d = hg_h(d, " caller=", w[6]); d = hg_h(d, "\r\nstack words=", w[7]);
    for (i = 0; i < 32u && i < w[7]; i++) d = hg_h(hg_s(d, i & 7u ? " " : "\r\n"), "", w[8 + i]);
    d = hg_s(d, "\r\n");
    return hg_rep_write(t, (u32)(d - t), "P323");
}

/* once, at frame 600 (D-arch-88: as telem.c tl_kbc_arm): reserve the record page through the allocator, the first candidate this console grants (cached RW; a fixed page nobody
 * reserved gets render targets, job 321-a). The allocator hands back the same physical page with the previous boot's bytes intact, so a valid record in it is that boot's stop:
 * write it to D:\crashes, then clear it (only after the write succeeded). */
static void pc_page_arm(void)
{
    u32 (__attribute__((stdcall)) *q)(u32 *) = (void *)pc_export(181), i, mm[9];              /* MmQueryStatistics */
    if (!q) return;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = sizeof mm; q(mm);
    for (i = 0; i < 4u && !pc_pg; i++) {
        if (mm[1] && pc_phys[i] + 0x1000u > mm[1] * 0x1000u) continue;            /* not on this console */
        pc_pg = (u32 *)dv_page_alloc(pc_phys[i]);                           /* cached RW, 4 KB aligned; counted in dv_mem */
    }
    if (!pc_pg) return;
    if (pc_pg[0] == PC_MAGIC) {
        if (pc_pg[1] != PC_WORDS * 4u || fx_crc((const u8 *)(pc_pg + 4), PC_WORDS * 4u) != pc_pg[2] || pc_write()) pc_pg[0] = 0;   /* bad, or written: not read again; a failed write keeps the record for the next boot */
    }
}

static void pt_kbc_arm(void)                        /* once, from pt_frame at frame 600: the export patch (stops end in a reset), then the record page */
{
    u8 *a = pc_export(96), *k = pc_export(95);
    pt_kbc_n = 0x80000000u;                         /* armed (once) */
    if (hg_reset && a && k) {                       /* no reset address, or a missing export: leave the stock halt rather than patch half */
        if (*a != 0x68u) { pt_kbc_patch(a, (u32)pc_stop_ex); pt_kbc_n++; }       /* already a push / ret: leave it */
        if (*k != 0x68u) { pt_kbc_patch(k, (u32)pc_stop_bc); pt_kbc_n++; }
    }
    pc_page_arm();
}

#if defined(RCTEST_STOP) || defined(RCTEST_EXC)
void rc_test_frame(void)                            /* every frame, test builds only (gov_frame) */
{
    static u32 n;
    if (++n != (u32)RCTEST_FRAMES) return;
#ifdef RCTEST_STOP
    ((void (__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))pc_export(96))(0x290u, 1u, 2u, 3u, 4u);
#else
    *(volatile u32 *)0 = 0x290u;                    /* an access violation in the game thread */
#endif
}
#endif
#pragma GCC pop_options
