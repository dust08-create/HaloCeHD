/* SPDX-License-Identifier: GPL-2.0-only
 * probe0 (#776, probe 0 of #774): a standalone xbe. Page 1 reports the host kernel's memory and bus setup; the "jump" build then does the quiesce
 * and a dry jump through a trampoline (paging off, copy, check, paint, power cycle). It writes no disk, no flash, no EEPROM (not even a read), reads no key,
 * and never touches port 0xCF9, the AC97 codec or 00:00.1/00:00.2.
 * The quiesce sequence and the trampoline (tramp.asm) are derived in part from OXOS (GPL-2.0, v0.6.9, https://github.com/kooscode/oxos).
 * Licence, derivation and changes: loader/NOTICE.md; the licence text: loader/LICENSE. */
#include "probe0.h"

#ifndef PROBE_JUMP
#define PROBE_JUMP 0
#endif
const volatile u32 probe_jump = PROBE_JUMP;

#define WHITE  0xFFFFFF
#define YELLOW 0xFFE040
#define GREEN  0x40E040
#define RED    0xFF4040
#define AMBER  0xFFA000
#define GREY   0xA0A0A0
#define SELF_MAP 0xC0300000u

_Static_assert(STAGE_WIN_LO > FORBID_LOW_HI, "the staging window starts above the first 16 MB");
_Static_assert(STAGE_WIN_HI < FORBID_TOP_LO, "the staging window ends below the GPU's top-of-memory area");
_Static_assert(BLK_SRC >= PB_STACK_TOP && BLK_SRC + BLK_LEN <= BLK_DST && BLK_DST + BLK_LEN <= STAGE_SIZE, "test blocks sit apart, inside the block, above the stack");
_Static_assert(TR_CODE > PB_GDTR + 6 && TR_CODE + TR_CODE_MAX <= PB_STACK_LOW && PB_STACK_LOW < PB_STACK_TOP && PB_STACK_TOP <= BLK_SRC, "code, stack and blocks do not overlap");

/* ---- what page 1 shows ---- */
static struct {
    u32 cr0, cr3, cr4, gdt_base, idt_base, cap, def, vcnt, pat_lo, pat_hi, hb84, pfb200, pfb204, pfb20c;
    u32 pde_self, pde_low, pde_80, pde_stage, ide_st, bm_st, scr, scr_ok, ram_pages;
    u32 mtrr_ok, pat_ok, selfmap, pse, fb_ok;
    u16 gdt_lim, idt_lim;
    u32 var_lo[8][2], var_hi[8][2];
    u32 stage_va, stage_phys, stage_region, tramp_len;
    const char *stage_why;
    char path[96];
    u16 kv[4];
} S;

static char ln[80];
static u32 ln_n;
static void s_(const char *s) { while (*s) ln[ln_n++] = *s++; }
static void h_(u32 v, u32 digits) {
    for (u32 i = digits; i-- > 0;)
        ln[ln_n++] = "0123456789ABCDEF"[(v >> (4 * i)) & 15];
}
static void d_(u32 v) {
    char t[11];
    u32 n = 0;
    do {
        t[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n)
        ln[ln_n++] = t[--n];
}
static void put(u32 row, u32 rgb) {
    ln[ln_n] = 0;
    gfx_clear_rows(row, 1);
    gfx_text(0, row, ln, rgb);
    ln_n = 0;
}

static volatile u32 *pde_ptr(void) { return (volatile u32 *)SELF_MAP; }
static u32 g_end; /* first free text row below page 1 */

/* The IDE bus-master I/O base (PCI 00:09.0 register 0x20): 0 unless it is an I/O base in the range the MCPX uses (0xFF00-0xFFF0, 16-byte aligned). */
static u16 ide_bm_base(void) {
    u32 bar4 = pci_r32(9, 0x20);
    u32 base = bar4 & 0xFFFC;
    if (!(bar4 & 1) || (bar4 >> 16) != 0 || base < 0xFF00 || base > 0xFFF0 || (base & 0xF))
        return 0;
    return (u16)base;
}

static void gather(void) {
    __asm__ volatile("movl %%cr0,%0" : "=r"(S.cr0));
    __asm__ volatile("movl %%cr3,%0" : "=r"(S.cr3));
    __asm__ volatile("movl %%cr4,%0" : "=r"(S.cr4));
    u8 d[6];
    __asm__ volatile("sgdt %0" : "=m"(d));
    S.gdt_lim = (u16)(d[0] | d[1] << 8);
    S.gdt_base = d[2] | d[3] << 8 | d[4] << 16 | (u32)d[5] << 24;
    __asm__ volatile("sidt %0" : "=m"(d));
    S.idt_lim = (u16)(d[0] | d[1] << 8);
    S.idt_base = d[2] | d[3] << 8 | d[4] << 16 | (u32)d[5] << 24;
    S.pse = (S.cr4 >> 4) & 1;

    u32 f = cpuid_edx1();
    S.mtrr_ok = (f >> 12) & 1;
    S.pat_ok = (f >> 16) & 1;
    if (S.mtrr_ok) {
        u32 lo, hi;
        rdmsr(0xFE, &lo, &hi);
        S.cap = lo;
        S.vcnt = lo & 0xFF;
        rdmsr(0x2FF, &S.def, &hi);
        for (u32 i = 0; i < S.vcnt && i < 8; i++) {
            rdmsr(0x200 + 2 * i, &S.var_lo[i][0], &S.var_hi[i][0]);
            rdmsr(0x201 + 2 * i, &S.var_lo[i][1], &S.var_hi[i][1]);
        }
    }
    if (S.pat_ok)
        rdmsr(0x277, &S.pat_lo, &S.pat_hi);

    S.hb84 = pci_r32(0, 0x84);
    S.pfb200 = *(volatile u32 *)0xFD100200;
    S.pfb204 = *(volatile u32 *)0xFD100204;
    S.pfb20c = *(volatile u32 *)0xFD10020C;

    S.selfmap = k_valid(SELF_MAP) && (k_phys(SELF_MAP) & ~0xFFFu) == (S.cr3 & ~0xFFFu);
    if (S.selfmap) {
        S.pde_self = pde_ptr()[0x300];
        S.pde_low = pde_ptr()[0];
        S.pde_80 = pde_ptr()[0x200];
    }

    u32 v = 0;
    S.scr_ok = k_smb_read(0x1B, &v) == 0;
    S.scr = v & 0xFF;
    S.ide_st = inb(0x3F6);
    u16 bmb = ide_bm_base();
    S.bm_st = bmb ? inb((u16)(bmb + 2)) : 0xFF;
    S.ram_pages = k_ram_pages();

    u16 *kv = (u16 *)kthunk[K_KVERSION];
    for (u32 i = 0; i < 4; i++)
        S.kv[i] = kv ? kv[i] : 0;
    u32 *name = (u32 *)kthunk[K_IMAGENAME]; /* an ANSI_STRING: length, maximum length, buffer */
    if (name) {
        const char *b = *(const char **)(name + 1);
        u32 n = *(u16 *)name;
        if (b && n && n < sizeof S.path - 1) {
            memcpy(S.path, b, n);
            S.path[n] = 0;
        }
    }
}

/* Staging block: one allocation inside one empty 4 MB region of 16..60 MB. */
static void find_stage(void) {
    if (!S.selfmap) { S.stage_why = "NO SELF MAP"; return; }
    if (!S.pse) { S.stage_why = "CR4 PSE OFF"; return; }
    for (u32 r = STAGE_REGION_FIRST; r <= STAGE_REGION_LAST; r++) {
        if (pde_ptr()[r] != 0)
            continue;
        u32 lo = r << 22;
        u32 va = k_alloc(STAGE_SIZE, lo, lo + 0x3FFFFF, 0x1000, 0x4);
        if (!va)
            continue;
        u32 ph = k_phys(va);
        u32 cr3pg = S.cr3 & ~0xFFFu;
        if (ph < lo || ph + STAGE_SIZE - 1 > lo + 0x3FFFFF || (ph & 0xFFF) || (cr3pg >= ph && cr3pg < ph + STAGE_SIZE)) {
            S.stage_why = "BAD BLOCK";
            return;
        }
        S.stage_va = va;
        S.stage_phys = ph;
        S.stage_region = r;
        S.stage_why = 0;
        return;
    }
    S.stage_why = "NO FREE REGION";
}

static void page1(void) {
    gfx_clear_rows(0, gfx_rows());
    u32 r = 0;
    s_(PROBE_JUMP ? "PROBE0 DRY JUMP BUILD (#776)" : "PROBE0 REPORT ONLY (#776)");
    put(r++, YELLOW);
    s_("KERNEL ");
    d_(S.kv[0]); s_("."); d_(S.kv[1]); s_("."); d_(S.kv[2]); s_("."); d_(S.kv[3]);
    s_("  RAM "); d_(S.ram_pages / 256); s_("MB PAGES "); d_(S.ram_pages);
    put(r++, WHITE);
    s_("PATH ");
    {
        u32 len = 0, from = 0; /* one row: the last 44 characters, where the file name is */
        while (S.path[len])
            len++;
        if (len > 44)
            from = len - 44;
        for (u32 n = from; n < len; n++)
            ln[ln_n++] = S.path[n];
        put(r++, WHITE);
    }
    if (S.stage_va) {
        s_("STAGE PHYS "); h_(S.stage_phys, 8); s_(" REGION "); d_(S.stage_region); s_(" PDE "); h_(pde_ptr()[S.stage_region], 8);
    } else {
        s_("STAGE NONE: "); s_(S.stage_why ? S.stage_why : "?");
    }
    put(r++, WHITE);
    s_("CR0 "); h_(S.cr0, 8); s_(" CR3 "); h_(S.cr3, 8); s_(" CR4 "); h_(S.cr4, 8);
    put(r++, WHITE);
    s_("GDT "); h_(S.gdt_base, 8); s_(":"); h_(S.gdt_lim, 4); s_(" IDT "); h_(S.idt_base, 8); s_(":"); h_(S.idt_lim, 4);
    put(r++, WHITE);
    if (S.mtrr_ok) {
        s_("MTRR CAP "); h_(S.cap, 8); s_(" DEF "); h_(S.def, 8); s_(" VCNT "); d_(S.vcnt);
    } else {
        s_("MTRR NOT SUPPORTED");
    }
    put(r++, WHITE);
    if (S.pat_ok) {
        s_("PAT "); h_(S.pat_hi, 8); s_(":"); h_(S.pat_lo, 8);
    } else {
        s_("PAT NOT SUPPORTED");
    }
    put(r++, WHITE);
    for (u32 i = 0; i < S.vcnt && i < 8; i++) {
        s_("V"); d_(i); s_(" B"); h_(S.var_hi[i][0], 8); h_(S.var_lo[i][0], 8); s_(" M"); h_(S.var_hi[i][1], 8); h_(S.var_lo[i][1], 8);
        put(r++, GREY);
    }
    s_("HB84 "); h_(S.hb84, 8); s_(" SMC SCR "); if (S.scr_ok) h_(S.scr, 2); else s_("??");
    s_(" IDE "); h_(S.ide_st, 2); s_(" BM "); h_(S.bm_st, 2);
    put(r++, WHITE);
    s_("PFB 200 "); h_(S.pfb200, 8); s_(" 204 "); h_(S.pfb204, 8); s_(" 20C "); h_(S.pfb20c, 8);
    put(r++, WHITE);
    if (S.selfmap) {
        s_("PDE 300 "); h_(S.pde_self, 8); s_(" 0 "); h_(S.pde_low, 8); s_(" 200 "); h_(S.pde_80, 8);
    } else {
        s_("PDE: SELF MAP AT C0300000 NOT CONFIRMED");
    }
    put(r++, WHITE);
    s_("RAW VIDEO W "); d_(gfx_raw(0)); s_(" H "); d_(gfx_raw(1)); s_(" P "); d_(gfx_raw(2)); s_(" D "); d_(gfx_raw(3));
    s_(gfx_mode_valid() ? " (BEFORE SET)" : " NOT USABLE");
    put(r++, gfx_mode_valid() ? GREY : RED);
    s_("MODE "); h_(gfx_mode_word(), 8); s_(gfx_mode_how() == 1 ? " KEPT" : " SET 480P"); s_(" KRNL "); h_(gfx_cur_word(), 8); s_(" PACK "); d_(gfx_pack());
    put(r++, WHITE);
    d_(gfx_mode_w()); s_("X"); d_(gfx_mode_h()); s_(" P"); d_(gfx_mode_pitch()); s_(" FB "); h_(gfx_fb_phys(), 8);
    s_(" SM "); s_(S.selfmap ? "OK" : "NO"); s_(" PSE "); s_(S.pse ? "OK" : "NO");
    put(r++, S.selfmap && S.pse ? GREEN : RED);
    s_("LEAVE DISC TRAY EMPTY: THE WAY BACK MAY READ IT");
    put(r++, YELLOW);
    g_end = r;
}

/* ---- the dry jump ---- */

static u32 mapio(u32 phys, u32 dev, u32 bar_off) {
    if ((pci_r32(dev, bar_off) & ~0xFFFu) != phys || !(pci_r32(dev, 4) & 2))
        return 0; /* not where we expect, or memory decode off: leave it alone */
    return k_mapio(phys, 0x1000);
}

/* The disk is idle: not busy, no data request, bus master not active. Waits up to ms milliseconds. */
static int ide_idle(u16 bm, u32 ms) {
    for (u32 i = 0; i <= ms; i++) {
        u8 st = inb(0x3F6);
        u8 b = inb((u16)(bm + 2));
        if (!(st & 0x88) && !(b & 1))
            return 1;
        pm_wait_ms(1);
    }
    return 0;
}

/* After the first stage nothing can safely return to the host kernel: say why, show the refusal pattern, and wait for power off. */
static void __attribute__((noreturn)) stop(u32 after_stage, const char *why) {
    ln_n = 0;
    s_("STOPPED AFTER STAGE "); d_(after_stage); s_(": "); s_(why);
    put(g_end + 3, RED);
    led_raw(LED_REFUSED);
    for (;;)
        __asm__ volatile("hlt");
}

static void stage_begin(u32 n) {
    led_stage(n);
    gfx_box(n - 1, AMBER);
}
static void stage_end(u32 n) {
    gfx_box(n - 1, GREEN);
    pm_wait_ms(500);
}

static void ohci_stop(volatile u32 *r) {
    r[0x14 / 4] = 0xC000007F; /* HcInterruptDisable: all */
    r[0x04 / 4] = 0;          /* HcControl: USB reset state, every list off */
    r[0x08 / 4] = 1;          /* HcCommandStatus: host controller reset */
    for (u32 i = 0; i < 100 && (r[0x08 / 4] & 1); i++)
        udelay(1);
    r[0x04 / 4] = 0;          /* back to the reset state the reset leaves suspend in */
}

static void refuse(const char *why) {
    ln_n = 0;
    s_("REFUSED: "); s_(why); s_(". NO DEVICE STOPPED.");
    put(g_end + 1, RED);
    led_raw(LED_REFUSED);
    pm_wait_ms(20000);
    k_to_dashboard(); /* the LED goes back to the SMC; the way back may read the disc tray, hence the notice on page 1 */
}

static void __attribute__((noreturn)) do_jump(void) {
    u32 row = g_end + 1;
    S.tramp_len = (u32)((u8 *)tramp_end - (u8 *)tramp_start);
    if (!S.stage_va) refuse(S.stage_why ? S.stage_why : "NO STAGING");
    if (S.tramp_len > TR_CODE_MAX) refuse("TRAMPOLINE TOO BIG");
    if (!gfx_fb_phys()) refuse("NO FRAME BUFFER");
    u16 bm = ide_bm_base();
    if (!bm) refuse("IDE BUS MASTER BASE UNEXPECTED");
    if (!ide_idle(bm, 5000)) refuse("IDE NOT IDLE");

    /* map the register windows we will write (before interrupts go off: the kernel's mapper needs them) */
    u32 usb0 = mapio(MMIO_USB0, 2, 0x10), usb1 = mapio(MMIO_USB1, 3, 0x10), nic = mapio(MMIO_NIC, 4, 0x10), ac = mapio(MMIO_AC97, 6, 0x10);

    /* the stage block: parameters, GDT, trampoline copy, test block */
    u8 *P = (u8 *)S.stage_va;
    u32 ph = S.stage_phys;
    memset(P, 0, 0x1000);
    u32 *src = (u32 *)(P + BLK_SRC);
    u32 x = 0x1234567, sum = 0;
    for (u32 i = 0; i < BLK_LEN / 4; i++) {
        x = x * 1664525u + 1013904223u;
        src[i] = x;
        sum = ((sum << 1) | (sum >> 31)) + x;
    }
    memset(P + BLK_DST, 0, BLK_LEN);
    u32 *p = (u32 *)P;
    p[PB_MAGIC / 4] = 0x30425250; /* PRB0 */
    p[PB_SRC / 4] = ph + BLK_SRC;
    p[PB_DST / 4] = ph + BLK_DST;
    p[PB_LEN / 4] = BLK_LEN;
    p[PB_SUM / 4] = sum;
    p[PB_FB / 4] = gfx_fb_phys();
    p[PB_FBDW / 4] = gfx_fb_dwords();
    p[PB_FILL_OK / 4] = gfx_fill_word(0x00C000);
    p[PB_FILL_SUM / 4] = gfx_fill_word(0xE00000);
    p[PB_FILL_PG / 4] = gfx_fill_word(0x0000E0);
    p[PB_HOLD / 4] = 3 * 3375000;
    P[PB_LED_OK] = 0x0F;           /* GGGG */
    P[PB_LED_SUM] = 0xF0;          /* RRRR */
    P[PB_LED_PG] = 0x3C;           /* R R G G in quarter order */
    u32 *g = (u32 *)(P + PB_GDT);
    g[2] = 0x0000FFFF; g[3] = 0x00CF9A00; /* 0x08 flat code */
    g[4] = 0x0000FFFF; g[5] = 0x00CF9200; /* 0x10 flat data */
    P[PB_GDTR] = 23; P[PB_GDTR + 1] = 0;
    u32 gb = ph + PB_GDT;
    P[PB_GDTR + 2] = (u8)gb; P[PB_GDTR + 3] = (u8)(gb >> 8); P[PB_GDTR + 4] = (u8)(gb >> 16); P[PB_GDTR + 5] = (u8)(gb >> 24);
    memcpy(P + TR_CODE, (const void *)tramp_start, S.tramp_len);
    for (u32 i = 0; i < S.tramp_len; i++)
        if (P[TR_CODE + i] != ((const u8 *)tramp_start)[i])
            refuse("TRAMPOLINE COPY DIFFERS");
    u32 pde_idx = S.stage_region;

    gfx_text(0, row, "QUIESCE: AMBER = RUNNING, GREEN = DONE", YELLOW);
    s_("WINDOWS USB0 "); d_(usb0 != 0); s_(" USB1 "); d_(usb1 != 0); s_(" NIC "); d_(nic != 0); s_(" AC97 "); d_(ac != 0); s_(" (1 = MAPPED)");
    put(row + 1, GREY);
    /* 1 */ stage_begin(1);
    k_raise_irql(31);
    __asm__ volatile("cli" ::: "memory");
    stage_end(1);
    /* 2 */ stage_begin(2);
    outb(0x21, 0xFF);
    outb(0xA1, 0xFF);
    stage_end(2);
    /* 3 */ stage_begin(3);
    *(volatile u32 *)0xFD000140 = 0; /* NV2A interrupts off */
    stage_end(3);
    /* 4 */ stage_begin(4);
    if (usb0) ohci_stop((volatile u32 *)usb0);
    if (usb1) ohci_stop((volatile u32 *)usb1);
    stage_end(4);
    /* 5 */ stage_begin(5);
    if (nic) {
        volatile u32 *n = (volatile u32 *)nic;
        n[0x84 / 4] = 0; /* transmitter off */
        n[0x94 / 4] = 0; /* receiver off */
        for (u32 i = 0; i < 100000 && (n[0x98 / 4] & 1); i++)
            udelay(1);
        n[0x144 / 4] = 0x14; /* TxRxControl: reset */
        (void)n[0x144 / 4];
        udelay(10);
        n[0x144 / 4] = 0x04;
        n[0x104 / 4] = 0;
        n[0x100 / 4] = 0;
        n[0x188 / 4] = 0;
        n[0x004 / 4] = 0;     /* interrupt mask */
        n[0x000 / 4] = 0x1FF; /* acknowledge */
    }
    stage_end(5);
    /* 6 */ stage_begin(6);
    if (ac) {
        ((volatile u8 *)ac)[0x11B] = 0; /* PCM out DMA stopped; the codec's reset line is never touched */
        ((volatile u8 *)ac)[0x17B] = 0; /* S/PDIF out */
    }
    stage_end(6);
    /* 7 */ stage_begin(7);
    if (!ide_idle(bm, 2000)) /* idle again, now that interrupts are off: a transfer may have started since the first check */
        stop(6, "IDE BUSY WITH INTERRUPTS OFF");
    outb(bm, 0); /* IDE bus master command: stop */
    {
        static const u8 devs[] = {2, 3, 4, 5, 6, 9}; /* USB0, USB1, NIC, APU, AC97, IDE: bus mastering off. Not 00:00.1/.2, not the codec. */
        for (u32 i = 0; i < sizeof devs; i++)
            pci_w16(devs[i], 4, (u16)(pci_r32(devs[i], 4) & ~4u));
    }
    stage_end(7);
    /* 8 */ stage_begin(8);
    {
        volatile u32 *pmc = (volatile u32 *)0xFD000200; /* GPU engines: PFIFO and PGRAPH off, then on again */
        u32 en = *pmc;
        *pmc = en & ~0x1100u;
        *pmc = en;
    }
    stage_end(8);
    /* 9 */ stage_begin(9);
    if (pde_ptr()[pde_idx] != 0) /* empty when chosen; checked again right before the write */
        stop(8, "PAGE ENTRY NOT EMPTY");
    pde_ptr()[pde_idx] = (pde_idx << 22) | 0xE3; /* identity map the staging region: 4 MB page, present, writable, accessed, dirty */
    __asm__ volatile("movl %%cr3,%%eax; movl %%eax,%%cr3; wbinvd" ::: "eax", "memory");
    stage_end(9);
    /* 10 */ stage_begin(10);
    gfx_text(0, row + 2, "TRAMPOLINE: PAGING OFF, COPY, CHECK, PAINT", YELLOW);
    pm_wait_ms(500);
    ((void (*)(u32))(ph + TR_CODE))(ph);
    for (;;)
        __asm__ volatile("hlt");
}

static void countdown(u32 seconds, const char *a, const char *b) {
    u32 row = g_end;
    for (u32 s = seconds; s > 0; s--) {
        s_(a); d_(s); s_(" S. "); s_(b);
        put(row, YELLOW);
        pm_wait_ms(1000);
    }
}

void __attribute__((noreturn)) probe_main(void) {
    led_raw(LED_ALIVE); /* a sign of life that needs no screen: the file runs */
    gather();
    int screen = gfx_init();
    if (screen != GFX_OK) {
        /* No picture: the LED says why, for a minute, in both files; nothing risky runs, then the way back. */
        led_raw(screen == GFX_NOMODE ? LED_NOMODE : LED_NOSCREEN);
        pm_wait_ms(60000);
        k_to_dashboard();
    }
    led_raw(LED_PICTURE);
    find_stage();
    S.tramp_len = (u32)((u8 *)tramp_end - (u8 *)tramp_start);
    page1();
    if (PROBE_JUMP) {
        countdown(30, "DRY JUMP IN ", "POWER OFF TO CANCEL.");
        do_jump();
    }
    countdown(120, "REPORT ONLY. DASHBOARD IN ", "POWER OFF OK.");
    k_to_dashboard();
}

void __attribute__((noreturn)) _start(void) { probe_main(); }
