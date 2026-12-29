/* kern.c - which kernel is running, and a readable stop (memory module; #included by occ.c before fb_pool.c). #770.
 *
 * The mod was written against the stock / Cerbios kernel. OXOS (an open kernel that reports the same version 1.0.4627.1) differs where the mod
 * touches it: its contiguous-memory ceiling is two constants (the stock-kernel signature patch finds one), and a kernel stop is a screen, not a
 * hang. OXOS is told apart by its export 445 (oxos_version_text), which no stock or Cerbios kernel has: kx_has bounds-checks the export table,
 * so a table that ends before 445 answers 0.
 *
 * g_oxos is set once in kernel_init (10_core_hooks.asm calls kern_boot where it used to patch the limit). kern_boot itself skips the limit patch on
 * OXOS, the asm skips install_cold_boot_handler (the HalReturnToFirmware trap) there, and fb_pool_init and the dev disk simulator read it. On stock
 * and Cerbios kernels it is 0 and the code that runs is the old one (kern_boot is the ported patch_mem_limit_signature).
 *
 * kern_stop ends the boot with a readable screen: on OXOS export 414 (oxos_bug_check_status) sets the two status lines its bug-check screen comes up
 * with (a documented use: set before the screen is up), then KeBugCheckEx (ordinal 96) draws it with our bug check code and four parameters and halts.
 * Integer only (no SSE / MMX), boot time, so no occ_xsave. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define KERN_ORD_BUGCHECKEX  96u        /* KeBugCheckEx (stdcall, 5 arguments) */
#define KERN_ORD_BUGSTATUS   414u       /* OXOS oxos_bug_check_status (cdecl: Line1, Line2): the bug-check screen's two status lines */
#define KERN_ORD_OXOS        445u       /* OXOS oxos_version_text: present only on OXOS */

u32 g_oxos;                             /* 1 = the running kernel is OXOS (set by kern_boot) */
u32 g_thermal_ptr;                      /* OXOS export 452 (oxos_thermal) H720_THERMAL_BLOCK pointer, or 0 */

#ifdef DETCTR
/* #825 (S4b): the address of our kernel's stats block H720Stats (data export 446 oxos_disk_stats), or 0 on a kernel without it (stock, Cerbios, an older OXOS).
 * --det-ctr dev builds only (0 bytes elsewhere). PC: `xbx peek ks_stats` is the address; `xbx peek 0xADDR:LEN --full` reads the block, so no map by hand. */
u32 ks_stats;
#endif

typedef u32 __attribute__((aligned(1))) kern_u32u;   /* a dword at any byte (the constant sits at an odd offset in the machine code) */

/* kernel_init (replaces the asm patch_mem_limit_signature, same place in the order): detect the kernel, then on stock / Cerbios widen the 64 MB limit.
 * The stock MmAllocateContiguousMemoryEx holds the limit constant 0x3FDF once in its first 0x80 bytes; it becomes 0x7FCF so that contiguous allocations
 * may come from the upper 64 MB of a 128 MB console. The kernel's code pages are read-only: interrupts off, CR0.WP clear around the one store, CR0 and
 * EFLAGS back (the mod's other code patches). Not on OXOS: there the clamp is two constants (the first 0x3FDF at +0x32, the second at +0x3B of its
 * MmAllocateContiguousMemoryEx), and widening only the first leaves the clamp for every request above 0x7FCF and drops it for those between: the
 * ceiling has to change in OXOS itself (#771). */
void ud_boot(void);                                     /* diskmode.c (filesystem module, #786): the saved DISK SPEED, on this kernel only if it is ours */
void mem_v2_boot_attach(void);                          /* memory.c (#1380): attach OXOS ordinal 453 oxos_mm_v2_api (branchless noop fallback) */
extern u8 set_fan_floor, set_temp_cpu, set_temp_board, set_temp_hdd;   /* ui_opts.c: COOLING & FAN settings */

/* Push saved COOLING & FAN menu targets/floor into OXOS H720Thermal (ordinal 452). No-op on stock/Cerbios. */
void kern_thermal_apply(void)
{
    static const u8 floor_duty[9] = { 0u, 10u, 15u, 20u, 25u, 30u, 35u, 40u, 50u };
    volatile u8 *b = (volatile u8 *)g_thermal_ptr;
    if (!b || *(const volatile u32 *)b != 0x31543748u) return;
    b[0x0D] = (u8)(50u + (set_temp_cpu < 5u ? set_temp_cpu : 2u) * 5u);
    b[0x0E] = (u8)(45u + (set_temp_board < 5u ? set_temp_board : 2u) * 5u);
    b[0x0F] = (u8)(40u + (set_temp_hdd < 5u ? set_temp_hdd : 2u) * 5u);
    if (set_fan_floor == 0u) {
        b[0x11] = 0u;                                   /* Mode = 0: stock SMC auto */
    } else {
        b[0x10] = floor_duty[set_fan_floor < 9u ? set_fan_floor : 3u];
        if (b[0x11] == 0u) b[0x11] = 1u;                /* active curve; preserve failsafe Mode 2 if latched */
    }
}
static void kern_widen(void)
{
    u8 *fn, *p; u32 fl, cr0;
    fn = (u8 *)kx_export(166u);                         /* MmAllocateContiguousMemoryEx */
    for (p = fn; p < fn + 0x80; p++) {
        if (*(kern_u32u *)p != 0x00003FDFu) continue;
        __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
        __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
        *(volatile kern_u32u *)p = 0x00007FCFu;
        __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
        return;
    }
}

#if defined(TELEM) || defined(PLAYTEST)
#define RL_RBMAGIC        0x42523748u   /* 'H7RB' */
#define RL_L5_MAX_FAILS   3u            /* fails >= 3 triggers L5 escalation */
#define RL_HEALTHY_FRAMES 180u          /* settled Presents/frames before clearing fails */
#define RL_L5_NORMAL      0u
#define RL_L5_SHELL       1u            /* dev (TELEM): park in minimal xbx recovery shell */
#define RL_L5_COLD_RST    2u            /* playtest (!TELEM): cold-reboot via smc_reset_polled() */
#endif
#if defined(PLAYTEST) && !defined(TELEM)
static volatile u32 *kern_rb_cell(void);
static inline u32 rl_l5_decide(u32 magic, u32 fails, u32 is_telem, u32 is_playtest);
void __attribute__((noreturn)) smc_reset_polled(void);
#endif
#ifdef TELEM
void stk_paint(void);                                   /* dev/telem.c (#800): paint the main thread's unused stack for the high-water mark */
#endif
#if defined(TELEM) || defined(PLAYTEST)
static void kern_rb_write(volatile u32 *r, u32 fails, u32 cause_stage, u32 healthy);
#endif

void kern_boot(void)
{
#ifdef TELEM
    stk_paint();                                        /* #800: first, so every later boot frame counts */
#endif
    pf_cal_boot();                                      /* #789: the CPU's cycle counter rate, 2 ms against the PM timer (profiling module); no code that ran before it converts cycles to time (they run per frame or later) */
    g_oxos = kx_has(KERN_ORD_OXOS);
    if (!g_oxos) kern_widen();
    g_thermal_ptr = kx_has(452u) ? (u32)kx_export(452u) : 0u;
    kern_thermal_apply();
    mem_v2_boot_attach();                               /* #1380: bind OXOS Ring-0 MM v2 vtable (@453) or branchless noop fallback */
    pf_kern_boot_attach(mem_v2_api_get());              /* #1411: bind Ring-0 OXOS kern_prof counter block (NULL-safe for older kernels) */
#ifdef DETCTR
    ks_stats = kx_has(446u) ? (u32)kx_export(446u) : 0u;        /* (kx_has bounds-checks the table: a stock or Cerbios table ends before 446) */
#endif
    ud_boot();                                          /* #786: after the ini is loaded and the kernel is known; before Halo's init and its level cache work */
}

/* Stop with a readable screen. l1 (<= 24 chars: it is drawn large) and l2 (<= 45 chars) are the status lines of OXOS's bug-check screen; code and
 * p1..p4 are the bug check's code and parameters (shown in hex). On a kernel without the status export the bug check alone is drawn (or nothing,
 * as stock does). Never returns. */
static void __attribute__((noreturn)) kern_stop(const char *l1, const char *l2, u32 code, u32 p1, u32 p2, u32 p3, u32 p4)
{
    if (g_oxos) ((void (__attribute__((cdecl)) *)(const char *, const char *))kx_export(KERN_ORD_BUGSTATUS))(l1, l2);
    ((void (__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))kx_export(KERN_ORD_BUGCHECKEX))(code, p1, p2, p3, p4);
    for (;;) __asm__ volatile("cli; hlt"); /* cli-bounded: terminal halt */
}

/* Reset the box from any context (was the asm smc_reset_polled of 10_core_hooks.asm; #802: EXIT GAME on the main menu uses it in every flavour, the dev
 * PC command 5 `xbx reboot` jumps here). Interrupts off. The SMC power command (SMBus address 0x20 = SMC write, register 2, value 1 = reset; the
 * request HalWriteSMBusValue(0x20, 2, 0, 1) makes) is written by POLLING the MCPX SMBus host controller at I/O 0xC000 (status +0, control +2, address
 * +4, data +6, command +8; control 0x1A = start a byte-data write), not through the kernel's interrupt-driven driver, so it works on every kernel
 * (retail, host, ours). Every wait is bounded; if the SMC does not take it (error / timeout) or the box is still running ~1 s later, 0xCF9 = 0x0E
 * (CPU + MCPX reset: the kernel is reloaded from flash, the dashboard boots) is the last resort. Never returns. */
#define SMB_IO 0xC000u
#include "kio.h"                                  /* kio_in8, kio_out8, kio_out16 (and the others the kernel switch uses) */
void __attribute__((noreturn)) smc_reset_polled(void)
{
    u32 n;
    u8 s;
    __asm__ volatile("cli"); /* cli-bounded: bounded SMC poll + 0xCF9 + hlt */
#if defined(TELEM) || defined(PLAYTEST)
    kio_out8(0x70, 0x61);                               /* #763: mark intentional LEAVE GAME cold exit ('E') in Cerbios-safe CMOS */
    kio_out8(0x71, 'E');
#endif
    n = 0x20000;
    do {                                                /* a transfer of the kernel's still running: wait for the host to go idle */
        u16 w;
        __asm__ volatile("inw %w1, %0" : "=a"(w) : "Nd"((u16)SMB_IO));
        if (!(w & 0x0800)) break;
    } while (--n);
    kio_out16(SMB_IO, 0xFFFF);                          /* clear every status / error bit */
    {
        /* SMC write (0x20), reg 2 (power/reset), val 1 (reset), start byte-data (0x1A) */
        static const u8 smb_ops[8] = { 4, 0x20, 8, 0x02, 6, 0x01, 2, 0x1A };
        for (n = 0; n < 8; n += 2)
            kio_out8((u16)(SMB_IO + smb_ops[n]), smb_ops[n + 1]);
    }
    for (n = 0x100000; n; n--) {                        /* ~1 s of status reads at most */
        s = kio_in8(SMB_IO);
        if (!(s & 0x36)) continue;                      /* done (0x10) or an error bit */
        if (!(s & 0x24)) {
            u32 t0 = rdtsc32();
            while ((u32)(rdtsc32() - t0) < 733000000u) __asm__ volatile("");   /* taken: calibrated ~1 s deadline at 733 MHz */
        }
        break;
    }
    kio_out8(0xCF9, 0x0E);
    for (;;) __asm__ volatile("hlt");
}

#if defined(TELEM) || defined(PLAYTEST)
/* #763 Slice 3: H7RB STICKY-slack recovery block, L4 clean hardware quiesce, and L5 boot-loop escalation.
 * Strictly dev/playtest-only (0 bytes in release). Integer-only (no SSE / MMX). */

u32 kern_rb_settled;

static inline u32 rl_l5_decide(u32 magic, u32 fails, u32 is_telem, u32 is_playtest)
{
    if (magic != RL_RBMAGIC || fails < RL_L5_MAX_FAILS) return RL_L5_NORMAL;
    if (is_telem) return RL_L5_SHELL;
    if (is_playtest) return RL_L5_COLD_RST;
    return RL_L5_NORMAL;
}

static u32 kern_rb_addr_check(u32 va, u32 vs, u32 raw, u32 flags)
{
    u32 a, end;
    if (!(flags & 0x80000000u) || !vs || vs > raw) return 0u;
    end = va + raw;
    if (end < va) return 0u;
    if (vs > 0xFFFFFFFFu - va - 3u) return 0u;
    a = (va + vs + 3u) & ~3u;
    if (a > end || end - a < 16u) return 0u;   /* (a >= va: vs >= 1 and the overflow check above) */
    return a;
}

/* The H7RB cell in the kernel's STICKY slack, validated; 0 if none. The one walker for kern.c and the dev rl.c (#763 S3 review B2: was two copies).
 * sec (4 words, may be 0) gets the section's VA, VirtualSize, raw size and characteristics; st (may be 0) why: 1 none, 2 bad section or no room,
 * 3 MmIsAddressValid (export 174) refuses the cell, 4 ok. Reads memory only; writes nothing but sec / st. */
static volatile u32 *kern_rb_find(u32 *sec, u32 *st)
{
    const u8 *b = (const u8 *)0x80010000u;
    u32 nt = *(const u32 *)(b + 0x3Cu), ns = *(const u16 *)(b + nt + 6u), oh = *(const u16 *)(b + nt + 0x14u), i, a, va, vs, raw, fl;
    const u8 *s = b + nt + 0x18u + oh;
    typedef u32 (__attribute__((stdcall)) *mm_valid_fn)(const void *);
    mm_valid_fn valid = (mm_valid_fn)kx_export(174u);
    if (st) *st = 1u;
    if (!valid) return 0;
    /* #763 / #987 OXOS carrier bridge: prefer dedicated 16 B XK_PERSIST export (450)
     * when running on OXOS (never aliases wd_rb_t ordinal 448). */
    if (kx_has(450u)) {
        u32 oa = (u32)kx_export(450u);
        if (oa && (valid((const void *)oa) & 0xFFu) && (valid((const void *)(oa + 15u)) & 0xFFu)) {
            if (sec) { sec[0] = oa; sec[1] = 16u; sec[2] = 16u; sec[3] = 0x80000000u; }
            if (st) *st = 4u;
            return (volatile u32 *)oa;
        }
        if (st) *st = 3u;
        return 0;
    }
    if (ns > 32u) return 0;
    for (i = 0; i < ns; i++, s += 40u) {
        if (!(s[0] == 'S' && s[1] == 'T' && s[2] == 'I' && s[3] == 'C' && s[4] == 'K' && s[5] == 'Y' && !s[6])) continue;
        va = 0x80010000u + *(const u32 *)(s + 12u); vs = *(const u32 *)(s + 8u); raw = *(const u32 *)(s + 16u); fl = *(const u32 *)(s + 36u);
        if (sec) { sec[0] = va; sec[1] = vs; sec[2] = raw; sec[3] = fl; }
        a = kern_rb_addr_check(va, vs, raw, fl);
        if (!a) { if (st) *st = 2u; return 0; }
        if (!(valid((const void *)a) & 0xFFu) || !(valid((const void *)(a + 15u)) & 0xFFu)) { if (st) *st = 3u; return 0; }
        if (st) *st = 4u;
        return (volatile u32 *)a;
    }
    return 0;
}

static volatile u32 *kern_rb_cell(void) { return kern_rb_find(0, 0); }

static void kern_rb_write(volatile u32 *r, u32 fails, u32 cause_stage, u32 healthy)
{
#if defined(TELEM) || defined(PLAYTEST)
    u32 pend;
#endif
    if (!r) return;
#if defined(TELEM) || defined(PLAYTEST)
    /* Preserve H7_RB_FLAG_PKT_PEND (bit 1 = 2u) across warm relaunch / healthy
     * writes until h7_crash_boot_flush() consumes and clears it (#987 PR 3). */
    pend = (r[0] == RL_RBMAGIC) ? (r[3] & 2u) : 0u;
#endif
    r[0] = 0u;
    __asm__ volatile("" ::: "memory");
    r[1] = fails;
    r[2] = cause_stage;
#if defined(TELEM) || defined(PLAYTEST)
    r[3] = healthy | pend;
#else
    r[3] = healthy;
#endif
    __asm__ volatile("" ::: "memory");
    r[0] = RL_RBMAGIC;
}

static void __attribute__((unused)) kern_rb_mark_healthy(void)
{
    volatile u32 *r;
    if (kern_rb_settled) return;
    kern_rb_settled = 1u;
    r = kern_rb_cell();
#if defined(TELEM) || defined(PLAYTEST)
    if (r && r[0] == RL_RBMAGIC && (r[1] != 0u || (r[3] & ~2u) != 1u)) kern_rb_write(r, 0u, 0u, 1u);
#else
    if (r && r[0] == RL_RBMAGIC && (r[1] != 0u || r[3] != 1u)) kern_rb_write(r, 0u, 0u, 1u);
#endif
}

/* L4 clean hardware quiesce (#763 Slice 3): bounded, store-only NV2A/APU/AC97/OHCI/NIC/IDE quiesce.
 * Bypasses Halo D3D drain (0x18B498) and DSOUND FIFO poll (0x19AE4B). Zero GPU MMIO reads. */
static void __attribute__((unused)) rl_quiesce_hw(void)
{
    u32 t0, i;
    /* #763: OXOS _KiQuickReboot already calls _KiQuickRebootQuiesce; double-quiescing
     * (including AC97 0xFEC0010B..0x12C and un-drained APU 0xFE801100) locks 3/3 on OXOS. */
    if (g_oxos) return;
    __asm__ volatile("cli" ::: "memory"); /* cli-bounded: noreturn handoff into rl_kexec */
    /* NV2A (0xFD000000): store-only PFIFO/PGRAPH/PVIDEO/PMC quiesce matching OXOS ShowBugCheck() */
    *(volatile u32 *)0xFD000140u = 0u;     /* PMC_INTR_EN_0: GPU IRQs off */
    *(volatile u32 *)0xFD002500u = 0u;     /* PFIFO: channel switches off */
    *(volatile u32 *)0xFD003220u = 0u;     /* PFIFO: push buffer DMA fetch off */
    *(volatile u32 *)0xFD003250u = 0u;     /* PFIFO: puller off */
    *(volatile u32 *)0xFD400720u = 0u;     /* PGRAPH: FIFO off */
    *(volatile u32 *)0xFD008704u = 0x11u;  /* PVIDEO: overlay stopped */
    /* APU (0xFE800000): store-only halt */
    *(volatile u32 *)0xFE801004u = 0u;     /* APU IRQ enable off */
    *(volatile u32 *)0xFE801100u = 0u;     /* APU DSP/global control off */
    *(volatile u32 *)0xFE802000u = 0u;     /* APU FE control off */
    /* AC97 (0xFEC00100, ICH-style bus master): boxes PCM-in +0x00, PCM-out +0x10, mic +0x20, S/PDIF out +0x70 (MCPX ACI); control byte at box +0x0B,
     * 0 = run bit off. Global control +0x2C: 0x2 keeps the AC-link out of cold reset (bit 1) and turns off GIE / GPI interrupts; 0 would assert cold reset. */
    *(volatile u8 *)0xFEC0010Bu = 0u;      /* PCM-in bus-master control off */
    *(volatile u8 *)0xFEC0011Bu = 0u;      /* PCM-out bus-master control off */
    *(volatile u8 *)0xFEC0012Bu = 0u;      /* mic bus-master control off */
    *(volatile u8 *)0xFEC0017Bu = 0u;      /* S/PDIF out bus-master control off */
    *(volatile u32 *)0xFEC0012Cu = 0x2u;   /* AC97 global control: interrupts off, AC-link NOT reset */
    /* OHCI0 / OHCI1 (0xFED00000 / 0xFED08000): store-only UsbReset + IRQ disable */
    *(volatile u32 *)0xFED00004u = 0u;
    *(volatile u32 *)0xFED00014u = 0x80000000u;
    *(volatile u32 *)0xFED08004u = 0u;
    *(volatile u32 *)0xFED08014u = 0x80000000u;
    /* NIC (0xFEF00000, nForce MAC, forcedeth / nvnet register names): store-only. 0x088 is TransmitterStatus (read-only state), not RX control. */
    *(volatile u32 *)0xFEF00004u = 0u;     /* IrqMask: all off */
    *(volatile u32 *)0xFEF00084u = 0u;     /* TransmitterControl: TX start off */
    *(volatile u32 *)0xFEF00094u = 0u;     /* ReceiverControl (0x094; 0x08C is packet filter): RX start off */
    /* IDE: mask IRQ, stop primary bus-master DMA, TSC-bounded wait (<= 50 ms) for BSY clear */
    kio_out8(0x3F6u, 0x02u);               /* nIEN = 1 */
    kio_out8(0xFF60u, 0x00u);              /* BMIDE stop */
    t0 = rdtsc32();
    for (i = 0; i < 0x20000u; i++) {
        if (!(kio_in8(0x1F7u) & 0x80u)) break;
        if ((u32)(rdtsc32() - t0) >= 36666667u) break;   /* ~50 ms at 733 MHz */
    }
}
#endif

#pragma GCC pop_options
