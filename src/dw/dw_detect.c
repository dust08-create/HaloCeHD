/* dw_detect.c - what feeds the one fatal path (#659 design, slice S2 #671). TELEM and PLAYTEST builds only (release: none, D-arch-176).
 * #included by occ.c after dw_arena.c. Everything here is cold: it runs once at boot (the patch) or once per fatal event.
 *
 * Detectors, all armed from boot (dw_boot calls dw_detect_arm right after the arena is reserved, which is after patch_mem_limit_signature; #668 probe 1: the KeBugCheck
 * patch at kernel_init gives healthy video on a quick reboot, so the old "arm at Present 600" rule of telem.c / pt_crash.c is gone):
 *   - KeBugCheckEx (export 96) and KeBugCheck (95): a 6 byte `push entry; ret` patch (the sequence of telem.c tl_kbc_patch / pt_crash.c pt_kbc_patch, one copy now). An IDT[8]
 *     double fault is a task gate whose handler calls KeBugCheckEx(0x7F, 8) (#669), so it ends here too.
 *   - the unhandled exception: asm crash_filter and the #UD gate call dw_exc (cdecl) with EXCEPTION_POINTERS.
 *   - the fatal HalReturnToFirmware: asm cold_boot_handler calls dw_hrtf_trap.
 *   - the hang: hg_sec (clock ISR, hang.c) calls dw_fire(DW_CAUSE_HANG) with the ISR frame.
 * Every detector ends in dw_fire (dw_fire.c) and never returns to the kernel. The kernel survives a quick reboot, so dw_unhook puts the export bytes back before any reboot
 * that is not a crash recovery (bg_launch, telem_kexec); a crash recovery goes through telem_kexec, which calls it too.
 * SIMD: none (cold paths; the record copy is a short scalar loop). */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os")
u32 dw_kbc_state, dw_exc_n, dw_fatal_n, dw_planned;
static u32 dw_kfn[2];                                       /* the patched export addresses (0 = not patched) */
static u8 dw_korig[2][6];                                   /* their original first 6 bytes */

/* the stops: [esp] = the caller's return address, then the arguments (retail layout, stdcall). A stop never returns: dw_kbc_c ends in dw_fire's reboot; if it ever does return,
 * the SMC reset. The jump target of the patch is one of the two entries below (interrupts off, DF clear). */
__asm__(".text\n"
        ".globl dw_kbc_ex_entry\ndw_kbc_ex_entry:\n    pushfl\n    popl %ecx\n    cli\n    cld\n    pushl %ecx\n    pushl $0\n    jmp dw_kbc_join\n"
        ".globl dw_kbc_entry\ndw_kbc_entry:\n    pushfl\n    popl %ecx\n    cli\n    cld\n    pushl %ecx\n    pushl $1\n"
        "dw_kbc_join:\n    leal 8(%esp), %eax\n    pushl %eax\n    call dw_kbc_c\n"
        "1:  cli\n    wbinvd\n    jmp *hg_reset\n");
void dw_kbc_ex_entry(void);
void dw_kbc_entry(void);

static u32 dw_pgok(u32 a)                                   /* the dword at a is readable (MmIsAddressValid on its page and on the next when it straddles) */
{
    u8 (__attribute__((stdcall)) *v)(const void *) = (void *)kx_export(174);
    if ((u32)v == 0x80010000u || !a || (a & 3u)) return 0;
    return v((const void *)a) != 0;
}
/* the base of the 32-bit TSS that GDT selector sel names (type 9 / 0xB, readable), 0 = not one. g / lim: the GDT */
static u32 dw_tss(const u32 *g, u32 lim, u32 sel)
{
    const u32 *d; u32 b;
    sel &= 0xFFFFu;
    if ((sel & 4u) || sel < 8u || (sel | 7u) > lim) return 0;
    d = g + (sel >> 3) * 2u;
    if (!dw_pgok((u32)d) || ((d[1] >> 8) & 0x1Du) != 9u) return 0;
    b = d[0] >> 16 | (d[1] & 0xFFu) << 16 | (d[1] & 0xFF000000u);
    return b && dw_pgok(b) && dw_pgok(b + 0x50u) ? b : 0;
}
/* a double fault (KeBugCheckEx(0x7F, 8) from the IDT[8] task gate's handler): the faulting task is the DF TSS's backlink; its saved registers are the site. c = 12 CONTEXT-order words. 1 = found */
static u32 dw_df_site(u32 *c)
{
    struct { u16 lim; u32 base; } __attribute__((packed)) gdt; u32 tr, cur, prev; const u32 *t;
    __asm__ volatile("sgdt %0; str %1" : "=m"(gdt), "=r"(tr));
    if (!gdt.base || !dw_pgok(gdt.base)) return 0;
    cur = dw_tss((const u32 *)gdt.base, gdt.lim, tr);
    if (!cur) return 0;
    prev = dw_tss((const u32 *)gdt.base, gdt.lim, *(const u32 *)cur);          /* the backlink (low 16 bits of the first dword) */
    if (!prev || prev == cur) return 0;
    t = (const u32 *)prev;
    c[7] = t[8]; c[9] = t[9]; c[5] = t[10]; c[4] = t[11]; c[3] = t[12]; c[2] = t[13]; c[10] = t[14]; c[6] = t[15]; c[1] = t[16]; c[0] = t[17];
    c[8] = t[19] & 0xFFFFu; c[11] = t[20] & 0xFFFFu;
    return 1;
}
void __attribute__((used, noreturn)) dw_kbc_c(const u32 *sp, u32 which, u32 fl)
{
    u32 p[8], c[12], i;
    for (i = 0; i < 8u; i++) p[i] = 0;
    p[5] = dw_pgok((u32)sp) ? sp[0] : 0;                    /* the caller's return address */
    if (dw_pgok((u32)(sp + 1))) p[0] = sp[1];
    if (!which) for (i = 1; i < 5u; i++) if (dw_pgok((u32)(sp + 1 + i))) p[i] = sp[1 + i];
    p[6] = (u32)sp; p[7] = p[5];
    dw_fl0 = fl;
    if (!which && p[0] == 0x7Fu && p[1] == 8u && dw_df_site(c)) { p[7] = c[7]; dw_fire(DW_CAUSE_KBCEX, p, c); }   /* the double fault names its site */
    dw_fire(which ? DW_CAUSE_KBC : DW_CAUSE_KBCEX, p, 0);
    for (;;) __asm__ volatile("cli; wbinvd; jmp *hg_reset");
}

static void dw_patch(u32 i, u32 fn, u32 target)             /* push target; ret over the export's first 6 bytes (CR0.WP off around the stores) */
{
    u8 *f = (u8 *)fn; u32 j, cr0, fl;
    if (f[0] == 0x68u) { dw_kbc_state |= 4u; return; }      /* a push / ret is already there (a stale hook of an image that did not unhook): leave it, say so in the report */
    for (j = 0; j < 6u; j++) dw_korig[i][j] = f[j];
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    f[1] = (u8)target; f[2] = (u8)(target >> 8); f[3] = (u8)(target >> 16); f[4] = (u8)(target >> 24); f[5] = 0xC3u; f[0] = 0x68u;
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    dw_kfn[i] = fn; dw_kbc_state |= 1u << i;
}
void dw_detect_arm(void)
{
    u32 ex = (u32)kx_export(96), bc = (u32)kx_export(95);
    if (ex == 0x80010000u || bc == 0x80010000u || !hg_reset) { dw_kbc_state |= 8u; return; }   /* an export is absent, or no reset address: keep the stock halt rather than patch half */
    dw_patch(0, ex, (u32)dw_kbc_ex_entry);
    dw_patch(1, bc, (u32)dw_kbc_entry);
}
void dw_unhook(void)                                        /* the original bytes back (asm telem_kexec via telem_kbc_unhook, hang.c bg_launch) */
{
    u32 i, j, cr0, fl;
    if (!dw_kfn[0] && !dw_kfn[1]) return;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 2u; i++) if (dw_kfn[i]) { u8 *f = (u8 *)dw_kfn[i]; for (j = 0; j < 6u; j++) f[j] = dw_korig[i][j]; dw_kfn[i] = 0; }
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
}

/* asm crash_filter and the #UD gate (through crash_filter), cdecl, game thread, interrupts as the faulting code had them. The record is sealed first (dw_seal), then the boot guard's crash mark
 * (only at PASSIVE with no mod file call in flight: hg_crashed checks), then the way out (dw_leave_sealed). EXCEPTION_RECORD: code +0, flags +4, address +0xC, info0 +0x14, info1 +0x18; CONTEXT: edi.. at +0x208. */
u32 dw_exc(const u32 *ep)
{
    const u32 *rec = (const u32 *)ep[0], *ctx = (const u32 *)ep[1];
    u32 p[8], c[12], i;
    if (!dw_base) return 0;
    dw_exc_n++;
    for (i = 0; i < 12u; i++) c[i] = ctx[0x208u / 4u + i];
    p[0] = rec[0]; p[1] = rec[3]; p[2] = rec[5]; p[3] = rec[6]; p[4] = rec[1]; p[5] = 0; p[6] = c[10]; p[7] = c[7];
    if (!dw_seal(DW_CAUSE_EXC, p, c)) return 0;             /* the record is sealed first: a stalled D: write in the guard mark cannot lose it (the hang watchdog then ends in the reset, the record stays pending) */
    hg_crashed();
    dw_leave_sealed();
    return 0;
}

/* asm cold_boot_handler (HalReturnToFirmware trapped), cdecl: sp = the entry ESP ([0] the caller's return address, [1] the routine), eflags at the trap.
 * 0 = an ordinary reboot request (routine 1 / 2, interrupts on, below DISPATCH): the asm goes on as before. Fatal (a bugcheck's routine 4 / 0, or IF off, or IRQL >= 2): with dw
 * armed this never returns; otherwise 1 = reset at once (the asm's old fatal branch). */
u32 dw_hrtf_trap(const u32 *sp, u32 eflags)
{
    u32 irql = ((u8 (*)(void))kx_export(103))(), p[8], i;
    if ((sp[1] == 1u || sp[1] == 2u) && (eflags & 0x200u) && irql < 2u) {
#ifdef TELEM
        dk_restore();                                       /* #258: the disk simulation's hook out before an ordinary reboot (disk_sim.c, through telem.c) */
#endif
        return 0;
    }
    if (dw_planned) return 1;                               /* an intended reboot (PC cmd 5, hg_planned ran): the reset at once, no record */
    dw_fatal_n++;
    dw_fl0 = eflags;
    for (i = 0; i < 8u; i++) p[i] = 0;
    p[0] = sp[1]; p[1] = sp[0]; p[5] = sp[0]; p[6] = (u32)sp; p[7] = sp[0];
    dw_fire(DW_CAUSE_HRTF, p, 0);
    return 1;
}
#pragma GCC pop_options
#endif
