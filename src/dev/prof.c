// Included by telem / study / ptagent (TELEM) builds.
/* prof.c - governor SAMPLING PROFILER (debug builds; included from telem.c's TELEM section).
 * (#184: with the dev watchdog on, the gate holds hang.c's hg_isr, which chains to the kernel handler: prof_orig is then hg_isr, prof_isr stacks in front of it, uninstall puts hg_isr back.)
 * The kernel clock interrupt (IDT vector prof_vec, 0x30 = PIC IRQ0 on the Xbox, 1 kHz) is pointed at prof_isr, which
 * stores the interrupted EIP into a ring (prof_buf, ExAllocatePool) while prof_on, then jumps to the original ISR
 * (stack untouched). The PC drains the ring with the bulk 'dump' and attributes addresses to functions.
 *   prof_req (PC poke): 3 = probe only (read the IDT entry into prof_idt / prof_orig / prof_gate), 1 = install,
 *   2 = uninstall. prof_err: 1 handler not in the kernel, 2 no memory, 3 gate type unexpected, 4 re-install with a bigger ring than the first.
 * (telem / study = FLIGHTREC only; nothing in release): a fixed STOCK-CODE HISTOGRAM in the same ISR.
 *   Why the ISR and not timer DPC: the interrupted EIP is only reliably at hand at the clock interrupt's entry (ring 0 -> ring 0,
 *   no stack switch: the CPU pushed EIP / CS / EFLAGS on the interrupted stack, [ESP] at entry = 24(%esp) after our 6 pushes). A KDPC
 *   runs later (at the IRQL drop, after the kernel's own ISR), gets no trap-frame pointer, the Xbox kernel keeps no per-thread trap
 *   frame for kernel-mode interrupts (no user mode; KTHREAD.TrapFrame is not a sample source) and no KPCR / KPRCB field we know of holds
 *   the interrupted EIP (reasoned, not HW-checked); it would also never see code running
 *   at DISPATCH_LEVEL (DPCs, the kernel's dispatcher) and would book it to wherever the IRQL dropped. So: no DPC sampler.
 *   prof_req 5 = probe + install the hook (if not yet) + allocate / configure the histogram (no ring); 6 = reset (zero, count 0; keeps
 *   prof_hon). prof_hon (PC poke) = start 1 / stop 0. Buckets: prof_nb = ceil((prof_thi - prof_tlo) >> prof_hsh) u32 counters over the
 *   stock code [prof_tlo, prof_thi) (.text..XPP), then PROF_HX: [nb+0] cave (our code, [prof_clo, 0x80000000) minus burn), [nb+1] the
 *   slow-down burn ([prof_blo, +prof_bspan): the host pokes telem_burn_pt..telem_frame_start; 0 = none), [nb+2] kernel idle loop
 *   ([prof_ilo, +prof_ispan)), [nb+3] other kernel, [nb+4] other (data / below .text). prof_hn = samples while on (= the histogram sum).
 *   Default prof_hsh 4: 116071 buckets = 453 KB (fr_pool_alloc, once; prof_hsh 5 = 227 KB). prof_err 5 = a bigger histogram than the
 *   first allocation, 6 = bad range / shift. Rate = the kernel clock, 1 kHz (prof_div applies to the ring only). */
u32 prof_req, prof_on, prof_idx, prof_mask = 4095u, prof_vec = 0x30u;
u32 prof_sh = 5u, prof_scan = 1024u, prof_div = 1u, prof_dcnt, prof_hi, prof_bytes;
u32 *prof_buf;
u32 prof_orig, prof_idt, prof_gate, prof_installed, prof_err, prof_ticks;
/* records of (1 << prof_sh) dwords: [0] = interrupted EIP, then up to (1 << sh) - 1 return-address
 * candidates found scanning up to prof_scan dwords of the interrupted stack (values in code that follow a call
 * instruction: E8 rel32 / FF /2 forms), zero-filled. The scan stops at an unmapped page (PDE / PTE self-map check
 * at 0xC0300000 / 0xC0000000) so it cannot fault. prof_sh 0 = EIP only (the format). Every prof_div-th tick. */
#ifdef FLIGHTREC
#define PROF_HX 5u                                 /* extra buckets after the stock ones: cave, burn, kernel idle, kernel, other */
u32 prof_hon, prof_hn, prof_hsh = 4u, prof_tlo = 0x11000u, prof_thi = 0x1D6620u, prof_tspan, prof_nb, prof_hbytes;
u32 prof_blo, prof_bspan, prof_ilo = 0x8001E019u, prof_ispan = 0x27u, prof_clo = 0x3B5000u;   /* (kernel idle: governor HW profile; cave: build.py ORG) */
u32 *prof_hist;
/* #315: the fine CAVE histogram (our C code, one bucket per 1 << prof_csh bytes from prof_ccl, prof_cn buckets; the PC pokes the three before req 5: prof_csh 0 / prof_cn 0 = none) */
#ifdef HLPROF
u32 *prof_chist;
u32 prof_ccl, prof_cn, prof_csh = 3u, prof_chbytes;
#endif
#ifdef HLPROF
#define PROF_CAVE_ASM \
        "12: cmpl $0x80000000, %eax\n    jae 13f\n    cmpl prof_clo, %eax\n    jb 18f\n"                  /* the cave: the coarse bucket [nb+0] ... */ \
        "    movl prof_chist, %esi\n    testl %esi, %esi\n    jz 19f\n"                                     /* ... and #315's fine histogram over [prof_ccl, +prof_cn << prof_csh) */ \
        "    movl %eax, %ebx\n    subl prof_ccl, %ebx\n    movb prof_csh, %cl\n    shrl %cl, %ebx\n    cmpl prof_cn, %ebx\n    jae 19f\n" \
        "    incl (%esi,%ebx,4)\n    jmp 19f\n" \
        "18: addl $4, %edx\n    jmp 19f\n"
#else
#define PROF_CAVE_ASM \
        "12: cmpl $0x80000000, %eax\n    jae 13f\n    cmpl prof_clo, %eax\n    jae 19f\n    addl $4, %edx\n    jmp 19f\n"
#endif
#define PROF_HIST_ASM \
        "    movl prof_hist, %edi\n    testl %edi, %edi\n    jz 20f\n    cmpl $0, prof_hon\n    je 20f\n" \
        "    incl prof_hn\n    movl 24(%esp), %eax\n" \
        "    movl %eax, %edx\n    subl prof_tlo, %edx\n    cmpl prof_tspan, %edx\n    jae 11f\n" \
        "    movl prof_hsh, %ecx\n    shrl %cl, %edx\n    jmp 19f\n"                       /* stock code: (EIP - lo) >> sh */ \
        "11: movl prof_nb, %edx\n" \
        "    movl %eax, %ecx\n    subl prof_blo, %ecx\n    cmpl prof_bspan, %ecx\n    jae 12f\n    incl %edx\n    jmp 19f\n" \
        PROF_CAVE_ASM \
        "13: movl %eax, %ecx\n    subl prof_ilo, %ecx\n    cmpl prof_ispan, %ecx\n    jae 14f\n    addl $2, %edx\n    jmp 19f\n" \
        "14: addl $3, %edx\n" \
        "19: incl (%edi,%edx,4)\n" \
        "20:\n"
#else
#define PROF_HIST_ASM ""
#endif
static struct dev_scope prof_dev_scope __attribute__((used));
void prof_isr(void);
__asm__(".text\n.globl prof_isr\nprof_isr:\n"
        "    pushl %eax\n    pushl %ecx\n    pushl %edx\n    pushl %ebx\n    pushl %esi\n    pushl %edi\n"
        "    pushl $prof_dev_scope\n    call dev_begin\n    addl $4, %esp\n"
        "    incl prof_ticks\n"
        PROF_HIST_ASM
        "    cmpl $0, prof_on\n    je 9f\n"
        "    movl prof_buf, %edi\n    testl %edi, %edi\n    jz 9f\n"
        "    movl prof_dcnt, %eax\n    incl %eax\n    cmpl prof_div, %eax\n    jae 1f\n"
        "    movl %eax, prof_dcnt\n    jmp 9f\n"
        "1:  movl $0, prof_dcnt\n"
        "    movl prof_idx, %eax\n    andl prof_mask, %eax\n    movl prof_sh, %ecx\n    shll %cl, %eax\n"
        "    leal (%edi,%eax,4), %edi\n"
        "    movl 24(%esp), %eax\n    movl %eax, (%edi)\n    addl $4, %edi\n"
        "    testl %ecx, %ecx\n    jz 8f\n"
        "    movl $1, %edx\n    shll %cl, %edx\n    decl %edx\n"          /* edx = candidate slots */
        "    leal 36(%esp), %esi\n    movl prof_scan, %ecx\n"           /* 24 saved + EIP / CS / EFLAGS */
        "2:  testl %ecx, %ecx\n    jz 7f\n"
        "    testl $0xFFF, %esi\n    jnz 3f\n"
        "    movl %esi, %eax\n    shrl $22, %eax\n    movl 0xC0300000(,%eax,4), %eax\n"
        "    testl $1, %eax\n    jz 7f\n    testl $0x80, %eax\n    jnz 3f\n"
        "    movl %esi, %eax\n    shrl $12, %eax\n    movl 0xC0000000(,%eax,4), %eax\n    testl $1, %eax\n    jz 7f\n"
        "3:  movl (%esi), %eax\n    addl $4, %esi\n    decl %ecx\n"
        "    cmpl $0x11006, %eax\n    jb 2b\n    cmpl $0x1D6620, %eax\n    jb 4f\n"
        "    cmpl $0x3B5006, %eax\n    jb 2b\n    cmpl prof_hi, %eax\n    jae 2b\n"
        "4:  cmpb $0xE8, -5(%eax)\n    je 6f\n"
        "    cmpb $0xFF, -2(%eax)\n    jne 5f\n    movb -1(%eax), %bl\n    andb $0x38, %bl\n    cmpb $0x10, %bl\n    je 6f\n"
        "5:  cmpb $0xFF, -3(%eax)\n    jne 51f\n    movb -2(%eax), %bl\n    andb $0x38, %bl\n    cmpb $0x10, %bl\n    je 6f\n"
        "51: cmpb $0xFF, -6(%eax)\n    jne 2b\n    movb -5(%eax), %bl\n    andb $0x38, %bl\n    cmpb $0x10, %bl\n    jne 2b\n"
        "6:  movl %eax, (%edi)\n    addl $4, %edi\n    decl %edx\n    jnz 2b\n    jmp 8f\n"
        "7:  testl %edx, %edx\n    jz 8f\n    movl $0, (%edi)\n    addl $4, %edi\n    decl %edx\n    jmp 7b\n"
        "8:  incl prof_idx\n"
        "9:  pushl $prof_dev_scope\n    call dev_end\n    addl $4, %esp\n"
        "    popl %edi\n    popl %esi\n    popl %ebx\n    popl %edx\n    popl %ecx\n    popl %eax\n"
        "    jmp *prof_orig\n");
struct prof_idtr { u16 lim; u32 base; } __attribute__((packed));
static u32 prof_check(u32 old)                     /* the clock vector still the kernel's present 32-bit interrupt gate? 0 / prof_err */
{
    if ((old < 0x80010000u || old >= 0x80200000u) && old != (u32)hg_isr) return 1;   /* #184: hang.c's watchdog ISR sits on the gate (it chains to the kernel's); prof_isr goes in front of it */
    if ((prof_gate & 0x9F00u) != 0x8E00u) return 3;
    return 0;
}
#define prof_set hg_set                             /* the gate's handler offset, interrupts off (hang.c: one writer for the clock gate) */
#ifdef FLIGHTREC
static void prof_hzero(void)                        /* prof_hon is 0 (the ISR does not touch the histogram) */
{
    u32 i, n = prof_nb + PROF_HX;
    for (i = 0; i < n; i++) prof_hist[i] = 0;
#ifdef HLPROF
    if (prof_chist) for (i = 0; i < prof_cn; i++) prof_chist[i] = 0;
#endif
    prof_hn = 0;
}
static u32 prof_hcfg(void)                          /* req 5: allocate (once) + configure; 0 / prof_err */
{
    u32 sh = prof_hsh, span, nb, by;
    if (sh < 2u || sh > 12u || prof_thi <= prof_tlo) return 6;
    span = prof_thi - prof_tlo; nb = (span + (1u << sh) - 1u) >> sh; by = 4u * (nb + PROF_HX);
    if (prof_hist && by > prof_hbytes) return 5;
    prof_hon = 0; __asm__ volatile ("" ::: "memory");
    if (!prof_hist) { prof_hist = EXALLOC(by); if (!prof_hist) return 2; prof_hbytes = by; }
#ifdef HLPROF
    if (prof_cn && (prof_csh < 2u || prof_csh > 8u || prof_cn > 0x40000u)) return 6;
    if (prof_cn) {                                  /* #315: the fine cave histogram (allocated once; a later, bigger one is refused) */
        u32 cb = 4u * prof_cn;
        if (prof_chist && cb > prof_chbytes) return 5;
        if (!prof_chist) { prof_chist = EXALLOC(cb); if (!prof_chist) return 2; prof_chbytes = cb; }
    }
#endif
    prof_tspan = span; prof_nb = nb; prof_hzero();
    return 0;
}
#endif
static void prof_service(void)
{
    struct prof_idtr r; u8 *e; u32 old, u;
    u32 q = prof_req;
    if (!q) return;
    prof_req = 0;
#ifdef FLIGHTREC
    if (q == 6u) {                                  /* reset: zero while stopped, then the previous start / stop state */
        u32 on = prof_hon;
        if (!prof_hist) return;
        prof_hon = 0; __asm__ volatile ("" ::: "memory");
        prof_hzero(); __asm__ volatile ("" ::: "memory");
        prof_hon = on; return;
    }
#endif
    __asm__ volatile ("sidt %0" : "=m"(r));
    prof_idt = r.base;
    e = (u8 *)r.base + prof_vec * 8u;
    old = (u32)*(u16 *)e | ((u32)*(u16 *)(e + 6) << 16);
    prof_gate = *(u32 *)(e + 4) & 0xFFFFu;                         /* P / DPL / type byte + reserved */
    if (q == 3u) { if (!prof_installed) prof_orig = old; return; }
#ifdef FLIGHTREC
    if (q == 5u) {                                  /* histogram: no ring needed */
        if (!prof_installed && (u = prof_check(old)) != 0) { prof_err = u; return; }
        if ((u = prof_hcfg()) != 0) { prof_err = u; return; }
        if (!prof_installed) { prof_hi = (u32)&prof_mask; prof_orig = old; prof_set(e, (u32)prof_isr); prof_installed = 1; }
        return;
    }
#endif
    if (q == 1u && !prof_installed) {
        if ((u = prof_check(old)) != 0) { prof_err = u; return; }
        if (prof_sh > 7u) prof_sh = 7u;
        if (!prof_buf) { prof_bytes = (4u << prof_sh) * (prof_mask + 1u); prof_buf = EXALLOC(prof_bytes); }
        else if ((4u << prof_sh) * (prof_mask + 1u) > prof_bytes) { prof_err = 4; return; }   /* ring too small */
        prof_hi = (u32)&prof_mask;                                  /* C module code ends before its data */
        if (!prof_buf) { prof_err = 2; return; }
        prof_orig = old; prof_set(e, (u32)prof_isr);
        prof_installed = 1;
    } else if (q == 2u && prof_installed) {
        prof_set(e, prof_orig);
        prof_installed = 0; prof_on = 0;
#ifdef FLIGHTREC
        prof_hon = 0;
#endif
    }
}
