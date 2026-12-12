/* SPDX-License-Identifier: GPL-2.0-only
 * probe0 (#776): kernel imports, PCI, MSR, timing and the polled SMC. The SMC access and power-cycle write are derived in part from OXOS
 * (GPL-2.0, v0.6.9); see loader/NOTICE.md. */
#include "probe0.h"

#define SC __attribute__((stdcall))

/* The xbe's kernel thunk table: the loader replaces each ordinal (high bit set) with the export's address. The order is the enum in probe0.h. */
u32 kthunk[K_COUNT + 1] __attribute__((used)) = {
    0x80000000u | 160, /* KfRaiseIrql (fastcall) */
    0x80000000u | 45,  /* HalReadSMBusValue */
    0x80000000u | 49,  /* HalReturnToFirmware */
    0x80000000u | 166, /* MmAllocateContiguousMemoryEx */
    0x80000000u | 173, /* MmGetPhysicalAddress */
    0x80000000u | 174, /* MmIsAddressValid */
    0x80000000u | 181, /* MmQueryStatistics */
    0x80000000u | 177, /* MmMapIoSpace */
    0x80000000u | 183, /* MmUnmapIoSpace */
    0x80000000u | 324, /* XboxKrnlVersion (data: the thunk becomes its address) */
    0x80000000u | 326, /* XeImageFileName (data) */
    0x80000000u | 2,   /* AvSendTVEncoderOption */
    0x80000000u | 3,   /* AvSetDisplayMode */
    0,
};

u32 k_alloc(u32 bytes, u32 lowest, u32 highest, u32 align, u32 prot) {
    return ((u32(SC *)(u32, u32, u32, u32, u32))kthunk[K_MMALLOC])(bytes, lowest, highest, align, prot);
}
u32 k_phys(u32 va) { return ((u32(SC *)(u32))kthunk[K_MMPHYS])(va); }
u32 k_valid(u32 va) { return ((u32(SC *)(u32))kthunk[K_MMVALID])(va) & 0xFF; }
u32 k_mapio(u32 phys, u32 bytes) { return ((u32(SC *)(u32, u32, u32))kthunk[K_MMMAPIO])(phys, bytes, 0x204 /* read-write, no cache */); }
void k_unmapio(u32 va, u32 bytes) { ((void(SC *)(u32, u32))kthunk[K_MMUNMAPIO])(va, bytes); }
void k_raise_irql(u32 level) { ((u32(__attribute__((fastcall)) *)(u32))kthunk[K_RAISEIRQL])(level); }
u32 k_smb_read(u8 reg, u32 *out) { return ((u32(SC *)(u32, u32, u32, u32 *))kthunk[K_SMB_READ])(0x21, reg, 0, out); }
u32 k_ram_pages(void) {
    u32 st[9] = {sizeof st, 0};
    if (((u32(SC *)(u32 *))kthunk[K_MMSTATS])(st) != 0)
        return 0;
    return st[1]; /* TotalPhysicalPages */
}
void led_off(void);
void k_to_dashboard(void) {
    led_off();
    ((void(SC *)(u32))kthunk[K_TOFIRMWARE])(2); /* quick reboot: the host kernel starts its dashboard */
    for (;;)
        ;
}

/* PCI configuration mechanism 1, with interrupts off around each pair so a kernel thread cannot slip in between the two ports. Function 0 only. */
u32 pci_r32(u32 dev, u32 off) {
    u32 f = flags_cli();
    outl(0xCF8, 0x80000000u | (dev << 11) | (off & 0xFC));
    u32 v = inl(0xCFC);
    flags_restore(f);
    return v;
}
void pci_w16(u32 dev, u32 off, u16 val) {
    u32 f = flags_cli();
    outl(0xCF8, 0x80000000u | (dev << 11) | (off & 0xFC));
    outw((u16)(0xCFC + (off & 2)), val);
    flags_restore(f);
}

/* The MCPX ACPI PM timer (port 0x8008, 3.375 MHz, 32 bits) is the only clock used: no PIT, no kernel call. The loop count only bounds a timer that does not run. */
/* The counter may be 24 or 32 bits wide: every difference is masked to 24 bits, and a wait is cut into chunks of at most one second (3,375,000 ticks;
 * a 24-bit counter wraps after 4.97 s), so a chunk never spans a wrap. */
static void pm_wait_ticks(u32 ticks) {
    while (ticks) {
        u32 c = ticks > 3375000 ? 3375000 : ticks;
        ticks -= c;
        u32 start = inl(0x8008), guard = c + c / 4 + 16;
        while (guard--) {
            if (((inl(0x8008) - start) & 0xFFFFFF) >= c)
                break;
        }
    }
}
void udelay(u32 us) { pm_wait_ticks(us * 3375 / 1000 + 1); }
void pm_wait_ms(u32 ms) { pm_wait_ticks(ms * 3375); }

void rdmsr(u32 msr, u32 *lo, u32 *hi) { __asm__ volatile("rdmsr" : "=a"(*lo), "=d"(*hi) : "c"(msr)); }
u32 cpuid_edx1(void) {
    u32 a = 1, b, c, d;
    __asm__ volatile("cpuid" : "+a"(a), "=b"(b), "=c"(c), "=d"(d));
    return d;
}

int smc_write(u8 reg, u8 val) {
    for (int attempt = 0; attempt < 20; attempt++) {
        u32 f = flags_cli();
        outb(0xC004, 0x20);
        outb(0xC008, reg);
        outw(0xC006, val);
        outw(0xC000, inw(0xC000)); /* clear the status */
        outb(0xC002, 0x0A);        /* start a byte write */
        u8 st = 0;
        for (u32 i = 0; i < 100000; i++) {
            st = inb(0xC000);
            if (st & 0x36) /* done 0x10, timeout 0x20, collision 0x02, protocol error 0x04 */
                break;
        }
        flags_restore(f);
        if (st & 0x10)
            return 0;
        udelay(2000);
    }
    return 1;
}

/* SMC register 0x08: bits 7-4 red and bits 3-0 green, one bit per quarter of the cycle; register 0x07 = 1 takes the pattern. */
const u8 led_pattern[12] = {
    0x00,
    0x10 | 0x01,                             /* 1  O...  */
    0x30 | 0x03,                             /* 2  OO..  */
    0x70 | 0x07,                             /* 3  OOO.  */
    0xF0 | 0x0F,                             /* 4  OOOO  */
    0x10,                                    /* 5  R...  */
    0x30,                                    /* 6  RR..  */
    0x70,                                    /* 7  RRR.  */
    0xF0 | 0x0A,                             /* 8  R-O-R-O: quarters 1,3 orange, 2,4 red (bit order assumed bit 0 first) */
    0xF0 | 0x05,                             /* 9  the other way round */
    0x05,                                    /* 10 G.G. green blink: the trampoline is next */
    0x0F,                                    /* 11 GGGG */
};
static u8 led_used;
void led_raw(u8 pattern) {
    led_used = 1;
    smc_write(7, 1);
    smc_write(8, pattern);
}
void led_off(void) {
    if (led_used)
        smc_write(7, 0); /* back to the SMC's own pattern */
    led_used = 0;
}
void led_stage(u32 stage) {
    if (stage == 0 || stage >= 12)
        return;
    led_raw(led_pattern[stage]);
}

/* gcc may emit these for struct copies and loops. */
void *memcpy(void *d, const void *s, u32 n) {
    u8 *a = d;
    const u8 *b = s;
    while (n--)
        *a++ = *b++;
    return d;
}
void *memset(void *d, int c, u32 n) {
    u8 *a = d;
    while (n--)
        *a++ = (u8)c;
    return d;
}
