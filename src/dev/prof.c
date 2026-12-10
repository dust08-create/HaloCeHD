// Included by dev builds (TELEM).
/* prof.c - governor SAMPLING PROFILER (debug builds; included from telem.c's TELEM section).
 * The kernel clock interrupt (IDT vector prof_vec, 0x30 = PIC IRQ0 on the Xbox, 1 kHz) is pointed at prof_isr, which
 * stores the interrupted EIP into a ring (prof_buf, ExAllocatePool) while prof_on, then jumps to the original ISR
 * (stack untouched). The PC drains the ring with the bulk 'dump' and attributes addresses to functions.
 *   prof_req (PC poke): 3 = probe only (read the IDT entry into prof_idt / prof_orig / prof_gate), 1 = install,
 *   2 = uninstall. prof_err: 1 handler not in the kernel, 2 no memory, 3 gate type unexpected, 4 re-install with a bigger ring than the first.
 *   (#736: the stock-code histogram of the flight-recorder flavours, prof_req 5 / 6, is gone with them.) */
u32 prof_req, prof_on, prof_idx, prof_mask = 4095u, prof_vec = 0x30u;
u32 prof_sh = 5u, prof_scan = 1024u, prof_div = 1u, prof_dcnt, prof_hi, prof_bytes;
u32 *prof_buf;
u32 prof_orig, prof_idt, prof_gate, prof_installed, prof_err, prof_ticks;
/* records of (1 << prof_sh) dwords: [0] = interrupted EIP, then up to (1 << sh) - 1 return-address
 * candidates found scanning up to prof_scan dwords of the interrupted stack (values in code that follow a call
 * instruction: E8 rel32 / FF /2 forms), zero-filled. The scan stops at an unmapped page (PDE / PTE self-map check
 * at 0xC0300000 / 0xC0000000) so it cannot fault. prof_sh 0 = EIP only (the format). Every prof_div-th tick. */
static struct dev_scope prof_dev_scope __attribute__((used));
void prof_isr(void);
__asm__(".text\n.globl prof_isr\nprof_isr:\n"
        "    pushl %eax\n    pushl %ecx\n    pushl %edx\n    pushl %ebx\n    pushl %esi\n    pushl %edi\n"
        "    pushl $prof_dev_scope\n    call dev_begin\n    addl $4, %esp\n"
        "    incl prof_ticks\n"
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
    if (old < 0x80010000u || old >= 0x80200000u) return 1;
    if ((prof_gate & 0x9F00u) != 0x8E00u) return 3;
    return 0;
}
static void prof_set(u8 *e, u32 h)                  /* the gate's handler offset, interrupts off */
{
    u32 fl;
    __asm__ volatile ("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
    *(u16 *)e = (u16)h; *(u16 *)(e + 6) = (u16)(h >> 16);
    __asm__ volatile ("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
}
static void prof_service(void)
{
    struct prof_idtr r; u8 *e; u32 old, u;
    u32 q = prof_req;
    if (!q) return;
    prof_req = 0;
    __asm__ volatile ("sidt %0" : "=m"(r));
    prof_idt = r.base;
    e = (u8 *)r.base + prof_vec * 8u;
    old = (u32)*(u16 *)e | ((u32)*(u16 *)(e + 6) << 16);
    prof_gate = *(u32 *)(e + 4) & 0xFFFFu;                         /* P / DPL / type byte + reserved */
    if (q == 3u) { if (!prof_installed) prof_orig = old; return; }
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
    }
}
