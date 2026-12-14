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

#ifdef DETCTR
/* #825 (S4b): the address of our kernel's stats block H720Stats (data export 446 oxos_disk_stats), or 0 on a kernel without it (stock, Cerbios, an older OXOS).
 * --det-ctr dev builds only (0 bytes elsewhere). PC: `xbx peek ks_stats` is the address; `xbx peek 0xADDR:LEN --full` reads the block, so no map by hand. */
u32 ks_stats;
#endif

typedef u32 __attribute__((packed, aligned(1))) kern_u32u;   /* a dword at any byte (the constant sits at an odd offset in the machine code) */

/* kernel_init (replaces the asm patch_mem_limit_signature, same place in the order): detect the kernel, then on stock / Cerbios widen the 64 MB limit.
 * The stock MmAllocateContiguousMemoryEx holds the limit constant 0x3FDF once in its first 0x80 bytes; it becomes 0x7FCF so that contiguous allocations
 * may come from the upper 64 MB of a 128 MB console. The kernel's code pages are read-only: interrupts off, CR0.WP clear around the one store, CR0 and
 * EFLAGS back (the mod's other code patches). Not on OXOS: there the clamp is two constants (the first 0x3FDF at +0x32, the second at +0x3B of its
 * MmAllocateContiguousMemoryEx), and widening only the first leaves the clamp for every request above 0x7FCF and drops it for those between: the
 * ceiling has to change in OXOS itself (#771). */
void ud_boot(void);                                     /* diskmode.c (filesystem module, #786): the saved DISK SPEED, on this kernel only if it is ours */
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

void kern_boot(void)
{
    pf_cal_boot();                                      /* #789: the CPU's cycle counter rate, 2 ms against the PM timer (profiling module); no code that ran before it converts cycles to time (they run per frame or later) */
    g_oxos = kx_has(KERN_ORD_OXOS);
    if (!g_oxos) kern_widen();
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
    for (;;) __asm__ volatile("cli; hlt");
}

/* Reset the box from any context (was the asm smc_reset_polled of 10_core_hooks.asm; #802: EXIT GAME on the main menu uses it in every flavour, the dev
 * PC command 5 `xbx reboot` jumps here). Interrupts off. The SMC power command (SMBus address 0x20 = SMC write, register 2, value 1 = reset; the
 * request HalWriteSMBusValue(0x20, 2, 0, 1) makes) is written by POLLING the MCPX SMBus host controller at I/O 0xC000 (status +0, control +2, address
 * +4, data +6, command +8; control 0x1A = start a byte-data write), not through the kernel's interrupt-driven driver, so it works on every kernel
 * (retail, host, ours). Every wait is bounded; if the SMC does not take it (error / timeout) or the box is still running ~1 s later, 0xCF9 = 0x0E
 * (CPU + MCPX reset: the kernel is reloaded from flash, the dashboard boots) is the last resort. Never returns. */
#define SMB_IO 0xC000u
static inline u8 kio_in8(u32 p) { u8 v; __asm__ volatile("inb %w1, %0" : "=a"(v) : "Nd"((u16)p)); return v; }
static inline void kio_out8(u32 p, u8 v) { __asm__ volatile("outb %0, %w1" :: "a"(v), "Nd"((u16)p)); }
static inline void kio_out16(u32 p, u16 v) { __asm__ volatile("outw %0, %w1" :: "a"(v), "Nd"((u16)p)); }
void __attribute__((noreturn)) smc_reset_polled(void)
{
    u32 n;
    u8 s;
    __asm__ volatile("cli");
    for (n = 0x20000; n; n--) {                         /* a transfer of the kernel's still running: wait for the host to go idle */
        u16 w;
        __asm__ volatile("inw %w1, %0" : "=a"(w) : "Nd"((u16)SMB_IO));
        if (!(w & 0x0800)) break;
    }
    kio_out16(SMB_IO, 0xFFFF);                          /* clear every status / error bit */
    kio_out8(SMB_IO + 4, 0x20);                         /* SMC, write */
    kio_out8(SMB_IO + 8, 0x02);                         /* register 2: power / reset control */
    kio_out8(SMB_IO + 6, 0x01);                         /* 1 = reset */
    kio_out8(SMB_IO + 2, 0x1A);                         /* start, byte-data protocol */
    for (n = 0x100000; n; n--) {                        /* ~1 s of status reads at most */
        s = kio_in8(SMB_IO);
        if (!(s & 0x36)) continue;                      /* done (0x10) or an error bit */
        if (!(s & 0x24)) for (n = 0x40000000; n; n--) __asm__ volatile("");   /* taken: the SMC resets the box within ms; give it ~1 s */
        break;
    }
    kio_out8(0xCF9, 0x0E);
    for (;;) __asm__ volatile("hlt");
}

#pragma GCC pop_options
