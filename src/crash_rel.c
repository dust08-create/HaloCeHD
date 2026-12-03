/* crash_rel.c - release (no TELEM, no PLAYTEST): a kernel stop ends in a cold reboot, never in a halt (#290, D-arch-78, parent #166).
 * #included by occ.c before fsx.c in the release flavour only; the dev flavours have their own hooks (telem.c tl_kbc_arm, playtest.c pt_kbc_arm).
 *
 * The retail KeBugCheckEx (export 96) and KeBugCheck (95) halt the CPU with interrupts off, so a stop locks the box until a power cycle.
 * rc_arm patches both exports once per boot (the first 6 bytes become push rc_reset; ret: interrupts off, CR0.WP clear around the stores)
 * and rc_reset writes the caches back and asks the SMC for the reset by polling the SMBus host (smc_reset_polled's sequence in
 * 10_core_hooks.asm, in C: the asm label is not reachable from C and no asm line may be added, D-arch-18), 0xCF9 as the last resort.
 * rc_arm makes no kernel call (any allocator or statistics call from ini_load reboots the box after about 12 s on hardware). The patch costs nothing per frame.
 * Record (D-arch-87, D-arch-88, D-arch-80): the stop captures its code, four parameters, the caller and 32 stack words (the breadcrumb ring is an asm label,
 * not reachable from C without a new asm line, D-arch-18) into one reserved physical page, magic last, CRC-32. rc_page_arm reserves that page once, from gov_frame
 * at frame 600 (one compare per frame), through MmAllocateContiguousMemoryEx over telem's candidates, as tl_kbc_arm does; the allocator returns the same physical
 * page with the previous boot's bytes, which survive the SMC reset. A stop before frame 600 leaves no record (the reset still happens). Right after reserving, a
 * valid record is written as D:\crashes\crash0001.txt / crash0002.txt (two fixed slots, the oldest replaced; the report's first line holds its
 * sequence number) through crash0000.tmp + rename, only when the volume keeps 64 MiB free, then the page is cleared. Any failure gives up: no partial
 * file, the folder never holds more than two reports and one temp. Names: 8.3-style ASCII, far under the 42-character FATX limit.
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

static __attribute__((noinline)) void rc_patch(u8 *f, u32 to)   /* push to; ret over the first 6 bytes */
{
    __asm__ volatile("pushfl; cli; movl %%cr0, %%edx; movl %%edx, %%ecx; andl $0xFFFEFFFF, %%ecx; movl %%ecx, %%cr0\n\t"
                     "movl %0, 1(%1); movb $0xC3, 5(%1); movb $0x68, (%1)\n\t"
                     "movl %%edx, %%cr0; popfl"
                     :: "r"(to), "r"(f) : "eax", "ecx", "edx", "memory", "cc");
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

#define RC_MAGIC 0x30393252u               /* 'R290' */
#define RC_WORDS 40u                       /* which, code, p1..p4, caller, words kept, 32 stack words from the stop's return address up */
static const u32 rc_phys[4] = { 0x06000000u, 0x07000000u, 0x05000000u, 0x03F00000u };   /* telem's KBC_PHYS candidates */
static u32 *rc_pg;                         /* the record page: [0] magic (written last), [1] bytes, [2] CRC-32, [3] unused, then the words */
static u32 rc_nest;

static void __attribute__((noinline)) rc_save(u32 which, u32 caller, const u32 *a)   /* interrupts off, a stop: copy into the page */
{
    u32 *d = rc_pg + 4, i, n;
    if (!rc_pg || rc_nest++) return;
    rc_pg[0] = 0;
    d[0] = which; for (i = 0; i < 5u; i++) d[1 + i] = a[i];
    d[6] = caller; n = (0x1000u - ((u32)(a - 1) & 0xFFFu)) / 4u; if (n > 32u) n = 32u;   /* never past the page of the stack pointer: that one is mapped */
    d[7] = n; for (i = 0; i < 32u; i++) d[8 + i] = i < n ? a[i - 1] : 0u;
    rc_pg[1] = RC_WORDS * 4u; rc_pg[2] = fx_crc((const u8 *)d, RC_WORDS * 4u); rc_pg[0] = RC_MAGIC;
}
/* the patched exports land here with the retail layout: return address, code, p1..p4 */
static void __attribute__((noreturn, noinline)) rc_stop_ex(u32 code, u32 p1, u32 p2, u32 p3, u32 p4) { rc_save(0, (u32)__builtin_return_address(0), &code); rc_reset(); }
static void __attribute__((noreturn, noinline)) rc_stop_bc(u32 code) { rc_save(1, (u32)__builtin_return_address(0), &code); rc_reset(); }

#define RC_DIR "\\??\\D:\\crashes"
static char rc_p[40];
static u32 rc_path(const char *leaf)       /* RC_DIR + leaf into rc_p; the length */
{
    u32 n = 0; const char *s = RC_DIR;
    while (*s) rc_p[n++] = *s++;
    s = leaf; while (*s) rc_p[n++] = *s++;
    rc_p[n] = 0; return n;
}
static u8 *rc_s(u8 *d, const char *s) { while (*s) *d++ = (u8)*s++; return d; }
static u8 *rc_h(u8 *d, const char *s, u32 v) { d = rc_s(d, s); fx_hex(d, v); return d + 8; }
static const char rc_slot[2][15] = { "\\crash0001.txt", "\\crash0002.txt" };

/* the record in the page is valid: format it into the page's upper 3 KB and write it (see the header); every step may fail */
static void rc_write(void)
{
    u8 *t = (u8 *)rc_pg + 0x400, *d = t, c[17]; void *h; u32 n, i, e[2], sq[2], seq, tgt; unsigned long long av;
    const u32 *w = rc_pg + 4;
    n = rc_path(""); if (fx_open(rc_p, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return;      /* the folder, created when missing */
    i = fx_avail(h, &av); fx_close(h);
    if (i && av < 0x04000000ull + 0x1000u) return;                                           /* full storage: give up (the 64 MiB floor of shotfs.c) */
    for (i = 0; i < 2u; i++) {                                                               /* which slots exist, and their sequence numbers */
        n = rc_path(rc_slot[i]); e[i] = fx_open(rc_p, n, &h, 0x00100001u, 1, 0x60, 0x80) >= 0; sq[i] = 0;
        if (e[i]) {
            if (fx_rd(h, c, 17) == 17u) { u32 k; for (k = 9; k < 17u; k++) sq[i] = sq[i] << 4 | (u32)((c[k] & 15u) + (c[k] > '9' ? 9u : 0u)); }
            fx_close(h);
        }
    }
    seq = (e[0] && sq[0] > sq[1] ? sq[0] : e[1] ? sq[1] : sq[0]) + 1u;
    tgt = !e[0] ? 0u : !e[1] ? 1u : (s32)(sq[0] - sq[1]) < 0 ? 0u : 1u;                      /* a free slot, else the older report */
    d = rc_h(rc_s(d, "R290 SEQ="), "", seq);
    d = rc_s(d, w[0] ? "\r\nKeBugCheck" : "\r\nKeBugCheckEx");
    d = rc_h(d, " code=", w[1]); d = rc_h(d, " p1=", w[2]); d = rc_h(d, " p2=", w[3]); d = rc_h(d, " p3=", w[4]); d = rc_h(d, " p4=", w[5]);
    d = rc_h(d, " caller=", w[6]); d = rc_h(d, "\r\nstack words=", w[7]);
    for (i = 0; i < 32u && i < w[7]; i++) d = rc_h(rc_s(d, i & 7u ? " " : "\r\n"), "", w[8 + i]);
    d = rc_s(d, "\r\n");
    n = rc_path("\\crash0000.tmp");
    if (fx_open(rc_p, n, &h, 0x40110000u, 5, 0x60, 0x80) < 0) return;                        /* a stray temp of a failed earlier write is overwritten */
    if (!fx_io(h, 1, t, (u32)(d - t), 0) || !fx_flush(h)) { fx_unlink(h); fx_close(h); return; }
    if (e[tgt]) { n = rc_path(rc_slot[tgt]); if (fx_rm(rc_p, n, 0)) { fx_unlink(h); fx_close(h); return; } }   /* the oldest goes first: never three reports */
    n = rc_path(rc_slot[tgt]);
    if (fx_rename(h, rc_p, n, 0) < 0) fx_unlink(h);
    fx_close(h);
}

void rc_arm(void)                                   /* once per boot (fx_ini_load, the ini is read): only the patch; no kernel call that early */
{
    u8 *a = rc_export(RC_EXPORT_STOP), *k = rc_export(RC_EXPORT_STOP2);
    if (!a || !k) return;                           /* a missing export: leave the stock halt rather than patch half */
    if (*a != 0x68u) rc_patch(a, (u32)rc_stop_ex);
    if (*k != 0x68u) rc_patch(k, (u32)rc_stop_bc);
}

/* once, from gov_frame at frame 600 (D-arch-88: as telem.c tl_kbc_arm, which does the same at Present 600): reserve the record page through the allocator, the first
 * telem candidate this console grants (cached RW; a fixed page nobody reserved gets render targets, job 321-a). The allocator hands back the same physical page with
 * the previous boot's bytes intact, so a valid record in it is that boot's stop: write it to D:\crashes, then clear it. A stop before frame 600 leaves no record. */
void rc_page_arm(void)
{
    u32 (__attribute__((stdcall)) *al)(u32, u32, u32, u32, u32) = (void *)rc_export(166);     /* MmAllocateContiguousMemoryEx */
    u32 (__attribute__((stdcall)) *q)(u32 *) = (void *)rc_export(181), i, mm[9];              /* MmQueryStatistics */
    if (!al || !q) return;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = sizeof mm; q(mm);
    for (i = 0; i < 4u && !rc_pg; i++) {
        if (mm[1] && rc_phys[i] + 0x1000u > mm[1] * 0x1000u) continue;            /* not on this console */
        rc_pg = (u32 *)al(0x1000u, rc_phys[i], rc_phys[i] + 0xFFFu, 0x1000u, 4u);
    }
    if (!rc_pg) return;
    if (rc_pg[0] == RC_MAGIC) {
        if (rc_pg[1] == RC_WORDS * 4u && fx_crc((const u8 *)(rc_pg + 4), RC_WORDS * 4u) == rc_pg[2]) rc_write();
        rc_pg[0] = 0;                               /* consumed, or bad: either way not read again */
    }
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
