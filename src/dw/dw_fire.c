/* dw_fire.c - THE fatal path of the dw module (#659 design "One fatal path", slice S2 #671). TELEM and PLAYTEST builds only (release: none, D-arch-176). #included by occ.c after dw_detect.c.
 *
 * dw_fire(cause, p, ctx), from every detector (dw_detect.c, hang.c hg_sec):
 *   1. interrupts off, CR0.TS cleared, switch to the private fatal stack (arena +0x10000, 64 KB): a stack overflow or a trashed ESP cannot take the record down with it;
 *   2. a second entry (a fault inside this path) skips the record and goes straight to the reset;
 *   3. the record: cause words, registers, control state, IDT entries, kernel version, the hang watchdog's state, the ring heads, the GPU ownership snapshot (memory only: NO NV2A read,
 *      a CPU read of a wedged GPU never returns), 256 validated stack words. Sealed: the magic is written last (header [magic, bytes, crc-32 of the body, 0] at arena +0x1000), then
 *      DW_C_STATE = pending. An earlier record that nobody reported yet is kept and the new one is dropped (DW_C_DROPPED): the first failure is the root cause;
 *   4. leave: the quick reboot (telem_kexec: the kernel's own HalReturnToFirmware(2), 2.2-2.8 s to hello, works from the game thread, the clock ISR, a DPC and inside the KeBugCheckEx hook:
 *      #668 probes 3/9) while the build has it (telem set), the launch page is ready and fewer than DW_STREAK_MAX fires happened in a row without a healthy boot; else wbinvd and the polled SMC
 *      reset (hg_reset). It NEVER jumps to the kernel restart (0x8001df90: locks the console, #668 drill 3b) and never executes hlt.
 * DW_C_STAGE advances at each step, so a reset in the middle shows where the path died. The record is read by the next boot (dw_boot.c dw_report).
 * Cost: none until something dies; the drills below are one load per frame. SIMD: none, every path here is cold and the copies are short scalar loops. */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
u32 dw_nest, dw_drill, dw_mode, dw_osp, dw_fl0;   /* dw_mode: 0 = the whole path, 1 = seal the record and return, 2 = leave only (the record is already sealed); dw_osp: the caller ESP of a mode 1 call; dw_fl0: the EFLAGS the detector saw before its own cli (0 = none) */
static u32 dw_t0, dw_dr_cur, dw_dini, dw_dat;               /* tick at entry; the drill class in flight; the ini drill (dwd=, dwd_at=) */

struct dw_rec {                                             /* the sealed body; dw_boot.c prints it (the layout is private to the two files and the report text) */
    u32 ver, cause, boot, fires, tick, tsc, presents, irql, cr0, cr2, cr3, eflags, streak, drill, kbc_state, have;
    u32 p[8], regs[12], idt[6], kver[2], kts, hg[14], heads[DW_NRING], wait_cur, wait_t0, nst;
    u32 gown_fatal[24], gown_dpc[24];
    char tag[24];
    u32 st[DW_STACK_WORDS];
    u32 bm[7], bmf[2];                                              /* bm[0..4]: #698 NIC 0x94 / 0x98 / 0x84 / 0x88 and APU SECTL at hg_boot; bm[5..6]: #718 APU FIFO free count 0xFE820010 and front-end status 0xFE801000 at hg_boot; bmf[0..1]: the same two APU words at the fire */
    struct dwp_res pc;                                        /* #698: the DSOUND pool canary (dw_pool.c) at the fire */
};
_Static_assert(sizeof(struct dw_rec) + 16u <= 0x1000u, "dw_rec + its 16 byte header must fit the 4 KB record slot (DW_D_OFF_REC / DW_OFF_RECORD)");

static u8 dw_inb(u32 p) { u8 v; __asm__ volatile("inb %w1,%0" : "=a"(v) : "Nd"(p)); return v; }

/* S3 (#672): the disk quiesce, once per boot, before any reboot request. Interrupts are off: the kernel issues no next command, so the DMA in flight ends by itself.
 *   1. poll the IDE alternate status (0x3F6, no side effect) until BSY and DRQ are clear; the bus-master active bit (0xFF62) is waited on too but is best effort: only the device gates the flush;
 *   2. select the HDD: the kernel writes ((dev | 0xFA) << 4) to 0x1F6 (kernel 0x80029e14, 0x8002a051: master 0xA0, slave 0xB0), and the DVD is the slave on the same channel, so if its last command went
 *      to the DVD, 0x3F6 and 0x1F7 report the DVD. The select byte read BEFORE the change goes in the report (DW_C_QSEL). Never changed while BSY. 4 reads of 0x3F6 (~400 ns), then BSY/DRQ again;
 *   3. a polled FLUSH CACHE EXT (0xEA, LBA48), and on ERR (an LBA28-only drive aborts it) FLUSH CACHE (0xE7): a flush is only counted done when BSY is clear and ERR is not set. The status read clears the interrupt.
 * Every wait is bounded by DW_Q_*_LIM (a missing or dead drive reads 0xFF: it ends at the bound), so this can never hold the reset. #668 probe 7: idle 0.08 / 10.3 ms, flush 0.09 ms.
 * A second entry (a fault inside this routine comes back through the nested path) skips it and keeps the first attempt's evidence. No SIMD: polled port I/O. */
static u32 dw_qtried;
static u32 dw_gpuf;                                         /* #726: this fire is D3D's PGRAPH-error int3 (KeBugCheckEx 0x1E, breakpoint, inside q_d3d_service_pgraph 0x18A630..0x18A79F): dw_leave skips the quick reboot */
static u32 dw_hs_ok;                                         /* S4 (#673): this fire sealed a record, so dw_leave hashes and stashes (a dropped fire must not overwrite the first record's hash table) */
static void dw_hs(u32 *w);                                   /* dw_dump.c */
static u32 dw_qwait(u32 lim, u32 *a)                         /* alternate status until BSY and DRQ are clear (or the bound): 1 = idle */
{
    u32 t0 = rdtsc32();
    while (((*a = dw_inb(0x3F6)) & 0x88u) && rdtsc32() - t0 < lim) ;
    return !(*a & 0x88u);
}
static void dw_quiesce(u32 *w)
{
    u32 t0, t1, t2, q = 0, a = 0, st = 0, er = 0, tf = 0, sel = 0, i;
    if (dw_qtried) { w[DW_C_QSTAT / 4u] |= 8u; return; }
    dw_qtried = 1;
    w[DW_C_STAGE / 4u] = DW_STG_QUIESCE;
    t0 = rdtsc32();
    if (dw_qwait(DW_Q_IDLE_LIM, &a)) {
        while ((dw_inb(0xFF62) & 1u) && rdtsc32() - t0 < DW_Q_IDLE_LIM) ;   /* best effort: a stuck Active bit does not skip the flush */
        sel = dw_inb(0x1F6);
        __asm__ volatile("outb %0,%w1" :: "a"((u8)0xA0), "Nd"(0x1F6u));                                  /* the HDD (master) */
        for (i = 0; i < 4u; i++) a = dw_inb(0x3F6);
        sel |= dw_inb(0x1F6) << 8;
        q = dw_qwait(DW_Q_IDLE_LIM, &a);
    }
    t1 = rdtsc32() - t0;
    if (q) {
        __asm__ volatile("outb %0,%w1" :: "a"((u8)0xEA), "Nd"(0x1F7u));
        q |= 2u; t0 = rdtsc32();
        for (i = 0; i < 4u; i++) a = dw_inb(0x3F6);                                                       /* 400 ns before the first poll: BSY is not yet set right after the command write (#675, #672 follow-up) */
        while (((a = dw_inb(0x3F6)) & 0x80u) && rdtsc32() - t0 < DW_Q_FLUSH_LIM) ;
        st = dw_inb(0x1F7); er = dw_inb(0x1F1);
        if (!(a & 0x80u) && (st & 1u)) {                                                                  /* ERR: FLUSH CACHE EXT refused (LBA28 only): FLUSH CACHE */
            q |= 0x10u;
            __asm__ volatile("outb %0,%w1" :: "a"((u8)0xE7), "Nd"(0x1F7u));
            t2 = rdtsc32();                                                                                /* its own budget: the 0xEA wait must not eat the 0xE7 one (#675) */
            for (i = 0; i < 4u; i++) a = dw_inb(0x3F6);
            while (((a = dw_inb(0x3F6)) & 0x80u) && rdtsc32() - t2 < DW_Q_FLUSH_LIM) ;
            st = dw_inb(0x1F7); er = dw_inb(0x1F1);
        }
        tf = rdtsc32() - t0;
        if (!(a & 0x80u) && !(st & 1u)) q |= 4u;
    }
    w[DW_C_QIDLE / 4u] = t1; w[DW_C_QFLUSH / 4u] = tf; w[DW_C_QSEL / 4u] = sel;
    w[DW_C_QSTAT / 4u] = q | (a & 0xFFu) << 8 | st << 16 | er << 24;
}

#ifdef TELEM
/* ---- #684 probe (branch only, never merged): progress markers around every stock shutdown callback of the quick reboot ----
 * The kernel (Cerbios 3.1.0 Beta, PE stamp 0x693700D7) drains the list at 0x80042308 in its HalReturnToFirmware tail and calls [node] (stdcall, node pointer) for each entry. pr_wrap replaces each node's routine by
 * one of 8 thunks (pr_t0..7 -> pr_thk) that write the TSC into the arena before and after the real call (DWPR_C words), so a lock tells which callback it stopped in (enter set, leave 0) and a completed walk
 * leaves every slot closed. Nothing else changes: the real routine runs, the list order is the kernel's. pr_act (poke) is the ONE variable of a run:
 *   bit 0 unlink the nodes whose routine lies in D3D (0x18A000..0x18BFFF) instead of wrapping them, bit 1 the same for DSOUND (0x194000..0x19CFFF),
 *   bit 2 GPU interrupt masks to 0 (PMC 0xFD000140, PFIFO 0xFD002140, PGRAPH 0xFD400140, PCRTC 0xFD600140: stores only), bit 3 hold the APU GP (0xFE83FFFC = 0),
 *   bit 8 (0x100) take the quick reboot even after a GPU fatal (stock path: dw_gpuf would send it to the SMC reset). Cost: crash path only. SIMD: none (cold). */
u32 pr_act;
extern u32 pr_tt[DWPR_N];
void pr_thk(void);
__asm__(".text\n.balign 16\n.globl pr_thk\npr_thk:\n"                       /* stack [slot][ret][node]; the real routine gets the node again (stdcall pops it) */
        " movl (%esp), %ecx\n pushl %ecx\n call pr_enter\n addl $4, %esp\n"
        " pushl (%esp)\n call pr_orig\n addl $4, %esp\n"
        " pushl 8(%esp)\n call *%eax\n"
        " pushl (%esp)\n call pr_leave\n addl $4, %esp\n"
        " popl %ecx\n ret $4\n"
        ".balign 4\n.globl pr_tt\npr_tt:\n .long pr_t0, pr_t1, pr_t2, pr_t3, pr_t4, pr_t5, pr_t6, pr_t7\n"
        ".balign 16\npr_t0: pushl $0\n jmp pr_thk\n.balign 8\npr_t1: pushl $1\n jmp pr_thk\n.balign 8\npr_t2: pushl $2\n jmp pr_thk\n.balign 8\npr_t3: pushl $3\n jmp pr_thk\n"
        ".balign 8\npr_t4: pushl $4\n jmp pr_thk\n.balign 8\npr_t5: pushl $5\n jmp pr_thk\n.balign 8\npr_t6: pushl $6\n jmp pr_thk\n.balign 8\npr_t7: pushl $7\n jmp pr_thk\n");
u32 __attribute__((used, cdecl)) pr_orig(u32 slot) { return ((volatile u32 *)((u8 *)dw_base + DWPR_C))[8u + slot * 4u]; }
void __attribute__((used, cdecl)) pr_enter(u32 slot)
{
    volatile u32 *p = (volatile u32 *)((u8 *)dw_base + DWPR_C);
    u32 t = rdtsc32();
    p[3] = slot << 8 | 1u; p[7] = t; p[8u + slot * 4u + 2u] = t;
}
void __attribute__((used, cdecl)) pr_leave(u32 slot)
{
    volatile u32 *p = (volatile u32 *)((u8 *)dw_base + DWPR_C);
    u32 t = rdtsc32();
    p[3] = slot << 8 | 2u; p[7] = t; p[8u + slot * 4u + 3u] = t;
}
static void pr_wrap(u32 *w)
{
    volatile u32 *p = w + DWPR_C / 4u;
    const u8 *kb = (const u8 *)0x80010000u;
    u32 n, e, nd, cb, cut = 0, act = pr_act;
    for (n = 0; n < 0x20u; n++) p[n] = 0;
    p[1] = act; p[6] = rdtsc32();
    if (*(const u32 *)(kb + *(const u32 *)(kb + 0x3C) + 8u) != 0x693700D7u) return;   /* another kernel: its list head is elsewhere */
    p[5] = 1u;
    p[0] = 0x31305250u;                                                                  /* 'PR01' */
    e = *(volatile u32 *)0x80042308u;
    for (n = 0; e != 0x80042308u && n < DWPR_N + cut + 8u; ) {
        u32 nx;
        nd = e - 8u;
        if ((e & 3u) || !dw_pgok(e) || !dw_pgok(nd) || !dw_pgok(cb = *(volatile u32 *)nd) || !dw_pgok(nx = *(volatile u32 *)e)) { p[4] |= 0x80000000u; break; }
        if (((act & 1u) && cb - 0x18A000u < 0x2000u) || ((act & 2u) && cb - 0x194000u < 0x9000u)) {
            u32 pv = *(volatile u32 *)(e + 4u);
            if (!dw_pgok(pv)) { p[4] |= 0x80000000u; break; }
            ((void (HG_KS *)(u32, u32))kx_export(47))(nd, 0);                          /* the kernel's own unlink at IRQL 2 (HalRegisterShutdownNotification(node, FALSE)) */
            cut++; p[4] |= 1u << ((cb - 0x18A000u < 0x2000u) ? 0 : 1);
            if (*(volatile u32 *)pv == e) { p[4] |= 0x40000000u; break; }              /* it stayed linked: leave the rest to the kernel */
            e = nx;
            continue;
        }
        if (n >= DWPR_N) { p[4] |= 0x20000000u; break; }
        p[8u + n * 4u] = cb; p[8u + n * 4u + 1u] = nd;
        *(volatile u32 *)nd = pr_tt[n];                                                /* the kernel calls the thunk, which calls cb */
        n++; e = nx;
    }
    p[2] = n;
    if (act & 4u) { *(volatile u32 *)0xFD000140u = 0; *(volatile u32 *)0xFD002140u = 0; *(volatile u32 *)0xFD400140u = 0; *(volatile u32 *)0xFD600140u = 0; }
    if (act & 8u) *(volatile u32 *)0xFE83FFFCu = 0;
}
#endif

static void __attribute__((noreturn)) dw_leave(u32 *w, u32 allow_kexec)
{
    if (dw_hs_ok) dw_hs(w);                                  /* S4: the page hash + stash of the dump, before the quiesce (the disk is idled last, nearest to the reset) */
    dw_quiesce(w);
    w[DW_C_FIRE_MS / 4u] = *(volatile u32 *)kx_export(156) - dw_t0;
    w[DW_C_STAGE / 4u] = DW_STG_LEAVE;
    if (dw_isdf) { dw_isdf = 0; dw_df_tr(); }                /* a double fault: TR back on the interrupted task before the restart (#671) */
#ifdef TELEM
    /* #726: after a GPU fatal HalReturnToFirmware(2) runs D3D's shutdown notification (0x18B498): its drain waits on PFIFO/PGRAPH idle with the FIFO off and the error never acked, and re-enters the int3 at 0x18A760 (the kernel's own bugcheck, our hook is already out): a silent console. Straight to the SMC reset. */
    if (allow_kexec && (!dw_gpuf || (pr_act & 0x100u)) && telem_autorecover && tl_self_ldp && telem_kexec_addr && w[DW_C_STREAK / 4u] < DW_STREAK_MAX) {
        w[DW_C_STAGE / 4u] = DW_STG_KEXEC; w[DW_C_HS_RESET / 4u] = 1u;
        pr_wrap(w);                                          /* #684 probe: markers around every shutdown callback (and the one variable of the run, pr_act) */
        *(u8 **)kx_export(164) = tl_self_ldp;                /* LaunchDataPage: our own xbe (prepared at Present 60, telem.c tl_self_prep) */
        telem_relaunches++;
        __asm__ volatile("cli; wbinvd; jmp *%0" :: "r"(telem_kexec_addr) : "memory");   /* asm telem_kexec: unhooks, HalReturnToFirmware(2) */
    }
#endif
    w[DW_C_STAGE / 4u] = DW_STG_SMC; w[DW_C_HS_RESET / 4u] = 2u;
    __asm__ volatile("cli; wbinvd; jmp *%0" :: "r"(hg_reset) : "memory");
    for (;;) __asm__ volatile("" ::: "memory");
}

/* the stack words from sp that are readable: the first page and every page crossed are checked with MmIsAddressValid */
static u32 dw_stack(u32 *d, const u32 *sp, u32 n)
{
    u32 i;
    if (!sp || ((u32)sp & 3u)) return 0;
    for (i = 0; i < n; i++) {
        if ((!i || !(((u32)(sp + i)) & 0xFFFu)) && !dw_pgok((u32)(sp + i))) break;
        d[i] = sp[i];
    }
    return i;
}

void __attribute__((used)) dw_fire2(u32 cause, const u32 *p, const u32 *ctx, u32 fl)
{
    u8 *b = dw_base; u32 *w = (u32 *)b, *hd = (u32 *)(b + DW_OFF_RECORD), i, st;
    struct dw_rec *r = (struct dw_rec *)(b + DW_OFF_RECORD + DW_REC_HDR);
    const u32 *sp;
    u32 mode = dw_mode, dfc[12];
    if (mode != 2u) {
        dw_t0 = *(volatile u32 *)kx_export(156);
        dw_gpuf = (cause == DW_CAUSE_KBCEX && p[0] == 0x1Eu && p[1] == 0x80000003u && p[2] - 0x18A630u < 0x170u)   /* the bugcheck the DPC's int3 ends in */
               || (cause == DW_CAUSE_EXC && p[0] == 0x80000003u && p[1] - 0x18A630u < 0x170u);                  /* the same int3 seen by the exception filter (drill 10: t726pta2 C0117, stage 5 then a lock) */
#ifdef TELEM
        if (gown_fatal[23]) dw_gpuf = 1;                         /* any crash after D3D's PGRAPH error path ran this boot (memory only: gpu_own.c gown_dpc_hook): the GPU is in error, D3D's shutdown drain would hang */
#endif
    }
    if (mode == 1u ? dw_nest : dw_nest++) { w[DW_C_STAGE / 4u] = DW_STG_NESTED; dw_leave(w, 0); }
    w[DW_C_STAGE / 4u] = DW_STG_ENTER;
    if (mode != 2u && cause == DW_CAUSE_KBCEX && p[0] == 0x7Fu && p[1] == 8u) dw_isdf = 1;
    if (mode == 2u) dw_leave(w, 1);                                                  /* the record was sealed by the mode 1 call: only the way out is left */
    w[DW_C_FIRES / 4u]++; w[DW_C_STREAK / 4u]++; w[DW_C_FIRE_BOOT / 4u] = w[DW_C_BOOTSEQ / 4u];
    st = w[DW_C_STATE / 4u];
    if (st == DW_RS_PENDING || st == DW_RS_DUMPING) { w[DW_C_DROPPED / 4u]++; dw_leave(w, 1); }   /* the first unreported record stays: it is the root cause */
    w[DW_C_STAGE / 4u] = DW_STG_RECORD;
    if (!ctx && cause == DW_CAUSE_KBCEX && p[0] == 0x7Fu && p[1] == 8u && dw_df_site_on) {   /* a double fault (the IDT[8] task gate's KeBugCheckEx(0x7F, 8)): the site is the previous task's saved registers. Read here (private stack, nest guard set): a fault in this read ends in the reset, not a lock (#671) */
        if (dw_df_site(dfc)) { ctx = dfc; }
        w[DW_C_STAGE / 4u] = DW_STG_RECORD;
    }
    hd[0] = 0;
    for (i = 0; i < sizeof *r / 4u; i++) ((u32 *)r)[i] = 0;
    r->ver = 1; r->cause = cause; r->boot = w[DW_C_BOOTSEQ / 4u]; r->fires = w[DW_C_FIRES / 4u]; r->tick = dw_t0; r->tsc = rdtsc32(); r->presents = hg_beat;
    r->irql = ((u8 (*)(void))kx_export(103))();
    __asm__ volatile("movl %%cr0, %0; movl %%cr2, %1; movl %%cr3, %2" : "=r"(r->cr0), "=r"(r->cr2), "=r"(r->cr3));
    r->eflags = fl; r->streak = w[DW_C_STREAK / 4u]; r->drill = dw_dr_cur; r->kbc_state = dw_kbc_state;
    for (i = 0; i < 8u; i++) r->p[i] = p[i];
    if (ctx == dfc) r->p[7] = dfc[7];                                                /* the double fault's site is the eip hint */
    if (ctx) { for (i = 0; i < 12u; i++) r->regs[i] = ctx[i]; r->have = 1; }
    else { r->regs[7] = p[7]; r->regs[9] = fl; r->regs[10] = p[6]; }                                /* no registers: the eip hint and the stack pointer */
    {   struct { u16 lim; u32 base; } __attribute__((packed)) idt;
        __asm__ volatile("sidt %0" : "=m"(idt));
        if (idt.base && dw_pgok(idt.base + 8u * 0x30u + 4u)) { const u32 *g = (const u32 *)idt.base; r->idt[0] = g[12]; r->idt[1] = g[13]; r->idt[2] = g[16]; r->idt[3] = g[17]; r->idt[4] = g[96]; r->idt[5] = g[97]; }
    }                                                                                /* idt: [0..1] IDT[6] (#UD), [2..3] IDT[8] (double fault), [4..5] IDT[0x30] (the clock) */
    {   const u16 *kv = (const u16 *)kx_export(324); const u8 *kb = (const u8 *)0x80010000u;
        if ((u32)kv != 0x80010000u && dw_pgok((u32)kv)) { r->kver[0] = (u32)kv[0] | (u32)kv[1] << 16; r->kver[1] = (u32)kv[2] | (u32)kv[3] << 16; }
        r->kts = *(const u32 *)(kb + *(const u32 *)(kb + 0x3C) + 8u);                /* the kernel's PE TimeDateStamp */
    }
    r->hg[0] = hg_beat; r->hg[1] = hg_idle; r->hg[2] = hg_limit; r->hg[3] = hg_hold; r->hg[4] = fx_busy; r->hg[5] = hg_ints; r->hg[6] = hg_fired;
    r->hg[7] = hg_early_ph | hg_armed << 1 | bg_on << 4 | bg_st << 8; r->hg[8] = hg_stage; r->hg[9] = hg_seq; r->hg[10] = dw_t0;
    r->hg[11] = *(volatile u8 *)0x2E36B5 | (u32)*(volatile u8 *)0x2E36B6 << 8 | (u32)*(volatile u8 *)0x2E2CE0 << 16; r->hg[12] = hg_kern; r->hg[13] = dw_exc_n;
    for (i = 0; i < DW_NRING; i++) r->heads[i] = w[DW_C_RING_TAB / 4u + i * 4u + 3u];
    r->wait_cur = w[DW_C_WAIT_CUR / 4u]; r->wait_t0 = w[DW_C_WAIT_T0 / 4u];
#ifdef TELEM
    for (i = 0; i < 24u; i++) { r->gown_fatal[i] = gown_fatal[i]; r->gown_dpc[i] = gown_dpc[i]; }   /* the PGRAPH error snapshots of gpu_own.c (memory only; the CHECK mode exists in the telem set) */
#endif
    if (bg_tag) for (i = 0; i < 23u && bg_tag[i] && bg_tag[i] != ')'; i++) r->tag[i] = bg_tag[i];
    sp = (const u32 *)(ctx ? ctx[10] : p[6]);
    r->nst = dw_stack(r->st, sp, DW_STACK_WORDS);
    for (i = 0; i < 7u; i++) r->bm[i] = hg_bm[i];
    r->bmf[0] = *(volatile u32 *)0xFE820010u; r->bmf[1] = *(volatile u32 *)0xFE801000u;   /* #718: APU FIFO free count / front-end status at the fire (plain MMIO loads) */
    for (i = 0; i < sizeof dwp / 4u; i++) ((u32 *)&r->pc)[i] = ((const u32 *)&dwp)[i];
    hd[1] = sizeof *r; hd[2] = fx_crc((const u8 *)r, sizeof *r); hd[3] = 0;
    __asm__ volatile("" ::: "memory");
    hd[0] = DW_REC_MAGIC;                                                            /* the seal, last */
    w[DW_C_TRIES / 4u] = 0; w[DW_C_STATE / 4u] = DW_RS_PENDING;
    w[DW_C_STAGE / 4u] = DW_STG_SEALED;
    dw_hs_ok = 1;
    if (mode == 1u) return;
    dw_leave(w, 1);
}

/* mode 0: the whole path, never returns. mode 1: cli, private stack, the sealed record, then back on the caller's stack with the caller's EFLAGS (returns 1; 0 = dw not armed).
 * mode 2 (after mode 1): the way out only, never returns. dw_exc uses 1 then 2 so the boot guard's D: write (hg_crashed) runs with the record already sealed. */
static u32 dw_fire_m(u32 mode, u32 cause, const u32 *p, const u32 *ctx)
{
    u32 top, fl;
    if (!dw_base) return 0;
    __asm__ volatile("pushfl; popl %0; cli; clts" : "=r"(fl) :: "memory");
    if (dw_fl0) { fl = dw_fl0; dw_fl0 = 0; }                 /* the detector's own entry did the cli: its saved EFLAGS are the real ones */
    top = (u32)dw_base + DW_OFF_FSTACK + 0x10000u - 32u;
    dw_mode = mode;
    __asm__ volatile("movl %%esp, dw_osp\n\tmovl %%ebx, %%esp\n\tcld\n\tpushl %%esi\n\tpushl %%ecx\n\tpushl %%edx\n\tpushl %%eax\n\tcall dw_fire2\n"
                     "\tcmpl $1, dw_mode\n\tje 2f\n"
                     "1:\tcli\n\twbinvd\n\tjmp *hg_reset\n"
                     "2:\tmovl dw_osp, %%esp"
                     : "+a"(cause), "+d"(p), "+c"(ctx) : "b"(top), "S"(fl) : "memory", "cc");
    if (mode == 1u) __asm__ volatile("pushl %0; popfl" :: "r"(fl & ~0x100u) : "memory", "cc");   /* (back on the thread's stack, interrupts as the faulting code had them) */
    return 1;
}
u32 dw_fire(u32 cause, const u32 *p, const u32 *ctx) { return dw_fire_m(0, cause, p, ctx); }
u32 dw_seal(u32 cause, const u32 *p, const u32 *ctx) { return dw_fire_m(1, cause, p, ctx); }
void dw_leave_sealed(void) { dw_fire_m(2, 0, 0, 0); }

/* hg_sec (clock ISR, interrupts off): the heartbeat did not move for lim seconds. The ISR frame at hg_isp is [edx ecx eax EIP CS EFLAGS], the interrupted ESP follows it. */
void dw_hang(u32 lim)
{
    const u32 *f = (const u32 *)hg_isp; u32 p[8], c[12], i;
    if (!dw_base || !f) return;
    for (i = 0; i < 12u; i++) c[i] = 0;
    c[3] = f[0]; c[4] = f[1]; c[5] = f[2]; c[7] = f[3]; c[8] = f[4]; c[9] = f[5]; c[10] = hg_isp + 24u;
    p[0] = hg_idle; p[1] = hg_limit; p[2] = lim; p[3] = hg_hold; p[4] = fx_busy; p[5] = *(volatile u32 *)0x2E36B5; p[6] = c[10]; p[7] = c[7];
    dw_fire(DW_CAUSE_HANG, p, c);
}

/* ---- S9 (#678): the crash hold of the dev shell ----
 * dw_exc (the exception filter, the only Tier A detector) calls dw_hold after dw_seal and hg_crashed, on the game thread's own stack with interrupts as the faulting code had them (IF on). The game
 * thread then spins in a bounded loop; the clock interrupt, the scheduler and XNet's receive DPC keep running, so the xl driver answers `xbx peek` / `poke` / `recover` against the live,
 * frozen-in-place game state (the other game threads keep running: the held thread's own frame state does not move). Tier A = IF on, IRQL 0, no mod file call in flight (fx_busy), the
 * relaunch available (autorecover, launch page, the streak below DW_STREAK_MAX). Anything else (and a build without TELEM) goes straight to dw_leave_sealed.
 * SAFETY: the hold ALWAYS ends by itself. Two clocks, either one ends it: KeTickCount (ms, the clock ISR) after dw_hold_s seconds (at most DW_HOLD_MAX), and a TSC backstop of
 * dw_hold_s x 2e9 cycles (about 1.4 x the limit on the 1.4 GHz console, 2.7 x on a 733 MHz one) for a dead clock ISR. No kernel wait, no lock, no allocation. The hang watchdog (hg_limit)
 * is parked during the hold (it would see no Present and reset the console) and put back before the way out. Off by default (ini dwhold=, poke dw_hold_s): a normal crash path is unchanged.
 * The way out is the ordinary one: dw_leave_sealed hashes the (still hot) pages, quiesces the disk and quick-reboots into our own xbe. `resume` = that; `dump` = that plus a complete early-mode
 * dump at the next boot (DW_C_HOLD_DUMP); the deadline = that. SIMD: none (cold path, a polling loop). */
#ifdef TELEM
u32 dw_hold_s;
struct { u32 st, cmd, lim, left, n, eip, cause, why; } dw_hold_w;   /* st DW_H_*, cmd (PC writes: 1 resume, 2 dump + resume), lim seconds, left seconds, holds entered, the crash eip, the cause, why a hold was refused */
void dw_hold(void)
{
    u32 *w = (u32 *)dw_base, fl, lim, t0, el, ts, ts0, cmd, sv;
    const struct dw_rec *r = (const struct dw_rec *)((u8 *)dw_base + DW_OFF_RECORD + DW_REC_HDR);
    u64 acc, cap;
    if (!dw_hold_s || !dw_base) return;
    __asm__ volatile("pushfl; popl %0" : "=r"(fl));
    dw_hold_w.cause = r->cause; dw_hold_w.eip = r->regs[7]; dw_hold_w.cmd = 0; dw_hold_w.why = 0;
    if (!(fl & 0x200u)) dw_hold_w.why = 1;                                           /* interrupts off: the clock and the DPC cannot run */
    else if (((u8 (*)(void))kx_export(103))()) dw_hold_w.why = 2;                    /* IRQL above PASSIVE */
    else if (fx_busy) dw_hold_w.why = 3;                                             /* a mod file call is in flight (not Tier A) */
    else if (!(telem_autorecover && tl_self_ldp && telem_kexec_addr)) dw_hold_w.why = 4;   /* nothing to relaunch into */
    else if (w[DW_C_STREAK / 4u] >= DW_STREAK_MAX) dw_hold_w.why = 5;                /* the quick reboot is out of budget: straight to the SMC reset */
    if (dw_hold_w.why) { dw_hold_w.st = DW_H_REFUSED; return; }
    lim = dw_hold_s > DW_HOLD_MAX ? DW_HOLD_MAX : dw_hold_s;
    cap = (u64)lim * 2000000000u;
    dw_hold_w.lim = lim; dw_hold_w.left = lim; dw_hold_w.n++;
    sv = hg_limit; hg_limit = 0;                                                     /* the heartbeat watchdog: parked (it restarts below) */
    dw_hold_w.st = DW_H_HOLD;
    w[DW_C_STAGE / 4u] = DW_STG_HOLD;
    t0 = *(volatile u32 *)kx_export(156); ts0 = rdtsc32(); acc = 0; cmd = 0;
    for (;;) {
        ts = rdtsc32(); acc += (u32)(ts - ts0); ts0 = ts;                           /* (each pass is far below the 2^32 cycle wrap) */
        el = *(volatile u32 *)kx_export(156) - t0;
        dw_hold_w.left = el >= lim * 1000u ? 0u : lim - el / 1000u;
        cmd = dw_hold_w.cmd;
        if (cmd == 1u || cmd == 2u) break;
        dw_hold_w.cmd = 0;                                                           /* any other value: not a command */
        if (el >= lim * 1000u || acc >= cap) { cmd = 0; break; }
        __asm__ volatile("rep; nop" ::: "memory");
    }
    dw_hold_w.st = cmd == 2u ? DW_H_DUMP : cmd == 1u ? DW_H_RESUME : DW_H_TIMEOUT;
    if (cmd == 2u) w[DW_C_HOLD_DUMP / 4u] = 1u;
    w[DW_C_HOLD_RES / 4u] = dw_hold_w.st; w[DW_C_HOLD_MS / 4u] = *(volatile u32 *)kx_export(156) - t0;
    hg_idle = 0; hg_limit = sv;                                                      /* the watchdog guards the way out again, from a fresh count */
    w[DW_C_STAGE / 4u] = DW_STG_SEALED;
}
#endif

/* ---- the drills (hardware proof of each class, telem set only: the pokes live there) ----
 * `xbx poke dw_drill=u32:N` fires class N at the next governed frame; the ini keys dwd=N, dwd_at=F fire it once at Present F of that boot (an ini drill runs once per spec: the spec is kept
 * in DW_C_DRILL, so the recovery boot does not fire it again). Every drill is its own noinline function, so the report's site names it. */
#ifdef TELEM
static void __attribute__((noinline)) dw_drill_exc(void) { __asm__ volatile("movl $0xD71, 0x10" ::: "memory"); }
static void __attribute__((noinline)) dw_drill_kbc(void) { ((void (__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))kx_export(96))(0x290u, 1u, 2u, 3u, 4u); }
static void __attribute__((noinline)) dw_drill_dvd(void) { __asm__ volatile("outb %0,%w1" :: "a"((u8)0xB0), "Nd"(0x1F6u)); dw_drill_kbc(); }
static void __attribute__((noinline, noreturn)) dw_drill_spin(void) { for (;;) __asm__ volatile("" ::: "memory"); }
static void __attribute__((noinline, noreturn)) dw_drill_dispatch(void) { ((u8 (__attribute__((fastcall)) *)(u8))*(u32 *)0x1D66B8)(2); for (;;) __asm__ volatile("" ::: "memory"); }   /* KfRaiseIrql(DISPATCH_LEVEL) through the image's import slot */
static void __attribute__((noinline, noreturn)) dw_drill_held(void) { fx_busy = 1; for (;;) __asm__ volatile("" ::: "memory"); }
/* drill 10 (#726): D3D's PGRAPH error state without a real error: DISPATCH_LEVEL, PGRAPH FIFO access off (NV2A 0x400720 = 0, what q_d3d_service_pgraph does first and the int3 path never undoes), then the stock int3 at 0x18A760 */
static void __attribute__((noinline, noreturn)) dw_drill_gpu(void) { ((u8 (__attribute__((fastcall)) *)(u8))*(u32 *)0x1D66B8)(2); *(volatile u32 *)0xFD400720u = 0; __asm__ volatile("jmp *%0" :: "r"(0x18A760u) : "memory"); for (;;) ; }
/* #684 probe 7: the GPU stalled: PMC_ENABLE (0xFD000200) cleared (a store, no read), then the ordinary kernel stop */
static void __attribute__((noinline)) dw_drill_gstall(void) { *(volatile u32 *)0xFD000200u = 0; dw_drill_kbc(); }
static void __attribute__((noinline, noreturn)) dw_drill_df(void) { __asm__ volatile("cli; movl $0x10, %%esp; int3" ::: "memory"); for (;;) ; }
u32 dw_halt_addr;                                    /* asm install_cold_boot_handler: halt_spin (the spin that replaced the reset tails' hlt, #675) */
static void __attribute__((noinline, noreturn)) dw_drill_halt(void) { __asm__ volatile("jmp *%0" :: "r"(dw_halt_addr) : "memory"); for (;;) ; }   /* drill 9: in halt_spin with interrupts as they are (on: xbx poke works, and the watchdog also ends it); the real tails have IF off, where only a CPU-independent writer (the EP, S5) can poke halt_cell */
#endif
void dw_tick(void)
{
    u32 d, *w;
    if (!dw_base) return;
    w = (u32 *)dw_base;
    dw_dump_tick();                                   /* S4 (#673): the first-Present stamp and the deferred dump job */
    dw_notice_tick();                                 /* S5 (#674): the crash notice, once the relaunched game is up */
    if (hg_beat >= DW_HEALTHY_PRES && w[DW_C_STREAK / 4u]) w[DW_C_STREAK / 4u] = 0;   /* a boot that got this far is healthy: the quick reboot is allowed again */
#ifdef TELEM
    d = dw_drill;
    if (!d && dw_dini && hg_beat >= dw_dat && w[DW_C_DRILL / 4u] != (dw_dini << 16 | dw_dat)) {
        if (dw_dini == DW_D_WRITE && !(dw_inb(0xFF62) & 1u)) return;   /* an ini drill 7 waits for the DMA before it latches its spec, so it can still fire later */
        d = dw_dini; w[DW_C_DRILL / 4u] = dw_dini << 16 | dw_dat; }
    if (!d) return;
    if (d == DW_D_WRITE && !(dw_inb(0xFF62) & 1u)) return;   /* a poke: armed, waits (one port read per frame) until a DMA is in flight */
    dw_drill = 0; dw_dr_cur = d;
    dw_crumb(0xD0u, d, hg_beat);
    switch (d) {
    case DW_D_EXC: dw_drill_exc(); break;
    case DW_D_KBC: case DW_D_WRITE: dw_drill_kbc(); break;
    case DW_D_DVDSEL: dw_drill_dvd(); break;
    case DW_D_HANG: dw_drill_spin();
    case DW_D_DISPATCH: dw_drill_dispatch();
    case DW_D_HELD: dw_drill_held();
    case DW_D_DF: dw_drill_df();
    case DW_D_GPU: dw_drill_gpu();
    case DWPR_D_GSTALL: dw_drill_gstall(); break;
    case DW_D_HALT: if (dw_halt_addr) dw_drill_halt(); break;
    default: break;
    }
    dw_dr_cur = 0;
#else
    (void)d;
#endif
}
void dw_drill_ini(u32 cls, u32 at) { dw_dini = cls; dw_dat = at; }

#if defined(RCTEST_STOP) || defined(RCTEST_EXC)
/* H720_RCTEST=STOP | EXC[:FRAMES] (never a shipped build: only that environment switch adds it): the forced kernel stop / access violation after RCTEST_FRAMES frames (gov_frame calls this every frame;
 * moved here from the retired pt_crash.c, the release flavour has crash_rel.c's) */
#ifndef RCTEST_FRAMES
#define RCTEST_FRAMES 900
#endif
void rc_test_frame(void)
{
    static u32 n;
    if (++n != (u32)RCTEST_FRAMES) return;
#ifdef RCTEST_STOP
    ((void (__attribute__((stdcall)) *)(u32, u32, u32, u32, u32))kx_export(96))(0x290u, 1u, 2u, 3u, 4u);
#else
    *(volatile u32 *)0 = 0x290u;                    /* an access violation in the game thread */
#endif
}
#endif
#pragma GCC pop_options
#endif
