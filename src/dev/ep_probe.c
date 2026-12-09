/* ep_probe.c - #660 (#659): hardware probe for "can the Encode Processor (EP) be a watchdog". TELEM builds only (telem / study / ptagent); the release has none of it (0 B).
 * The EP itself is driven from the PC with xbx peek / poke (MMIO 0xFE85xxxx is reachable by the xl ops; tools/dsp/*.asm, epload.sh). This file only adds the CPU-side
 * drills that need code on the console: poke epp_req (then epp_arg first), the request runs once on the game thread from dk_tick, the answers are in epp_res[].
 *   1 = bounded interrupts-off spin of epp_arg ms (default 2000; keep it under hang_s): epp_res[0..1] = EP counters (P:0xFF hook counter, P:7 stock frame counter) before,
 *       [2..3] = the same after, [4] = TSC lo delta, [5] = request done (1). The EP frames that ran meanwhile = the EP kept going through a CPU lock.
 *   3 = interrupts-off spin forever (a real lock; needs a power cycle).
 * Recovery drills (the EP overwrites the code of a locked CPU, tools/dsp/ep_c.asm + epdrill.sh; the owner is at the console). The image is NOT identity mapped (its virtual
 * addresses are not the physical ones), so 6 first copies the spin code into one contiguous page whose physical address is the virtual address minus 0x80000000:
 *   6 = prepare: epp_res[6] = the page (VA, from dv_contig_alloc), [7] = the address of the "jmp $" in it. Page: +0 target, +4 flag, +0x100 code 1, +0x200 code 2.
 *   4 = interrupts off, then the literal spin "jmp $" (EB FE) in code 1. The EP overwrites those two bytes with nops; the code after them is jmp *hg_reset (smc_reset_polled).
 *       Success = the CPU leaves a tight loop it never has to refetch, and the console resets by itself.
 *   5 = interrupts off, then a flag poll (code 2): spin while [page+4] == 0, then jmp *[page]. The EP writes the target (hg_reset's value) and then the flag.
 *   7 = triple fault (the CPU stops). The page word at +8 is the heartbeat: ep_run bumps it once per Present once 6 has made the page; tools/dsp/ep_wd.asm watches it.
 * Nothing here touches the release image or a game structure. */
#define EPP_P(i) (((volatile u32 *)0xFE85A000u)[i])
u32 epp_req, epp_arg, epp_res[8], epp_pg;
u32 __attribute__((stdcall)) dv_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot);
void epp_t1(void);
void epp_t1e(void);
void epp_t2(void);
void epp_t2e(void);
__asm__(".text\n.balign 4\n.globl epp_t1\nepp_t1:\n cli\n nop\n nop\n nop\n .byte 0xEB, 0xFE, 0x90, 0x90\n jmp *hg_reset\n.globl epp_t1e\nepp_t1e:\n"
        ".balign 4\n.globl epp_t2\nepp_t2:\n cli\n1: cmpl $0, 4(%eax)\n je 1b\n jmp *(%eax)\n.globl epp_t2e\nepp_t2e:\n");

static void epp_spin(u32 ms)
{
    u32 f, lo0, lo1, hi;
    epp_res[0] = EPP_P(0xFFu); epp_res[1] = EPP_P(7u);
    __asm__ volatile("pushfl; popl %0; cli; rdtsc" : "=&r"(f), "=a"(lo0), "=d"(hi) :: "memory");
    do { __asm__ volatile("rdtsc" : "=a"(lo1), "=d"(hi) :: "memory"); } while (lo1 - lo0 < ms * 1399000u);   /* 1399 cycles per us (xbx link hello) */
    epp_res[4] = lo1 - lo0;
    if (f & 0x200u) __asm__ volatile("sti" ::: "memory");
    epp_res[2] = EPP_P(0xFFu); epp_res[3] = EPP_P(7u);
}
static void epp_copy(u32 dst, const void *src, const void *end)
{
    const u8 *s = (const u8 *)src, *e = (const u8 *)end;
    volatile u8 *d = (volatile u8 *)dst;
    while (s < e) *d++ = *s++;
}
void ep_run(void)
{
    u32 r = epp_req;
    if (epp_pg) ++*(volatile u32 *)(epp_pg + 8u);          /* the heartbeat word the EP watches (once per Present, from dk_tick) */
    if (!r) return;
    epp_req = 0;
    if (r == 1u) { epp_spin(epp_arg ? epp_arg : 2000u); epp_res[5] = 1u; }
    else if (r == 3u) { epp_res[5] = 3u; __asm__ volatile("cli"); for (;;) __asm__ volatile("" ::: "memory"); }
    else if (r == 6u) {
        u32 i;
        if (!epp_pg) epp_pg = dv_contig_alloc(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);
        if (!epp_pg) { epp_res[5] = 0xE6u; return; }
        for (i = 0; i < 0x1000u; i += 4u) *(volatile u32 *)(epp_pg + i) = 0;
        epp_copy(epp_pg + 0x100u, epp_t1, epp_t1e);
        epp_copy(epp_pg + 0x200u, epp_t2, epp_t2e);
        epp_res[6] = epp_pg; epp_res[7] = epp_pg + 0x104u; epp_res[5] = 6u;
    } else if (r == 7u) {                                  /* a stuck CPU by triple fault: null IDT limit, int3 (nothing but hardware gets it back) */
        struct { u16 lim; u32 base; } __attribute__((packed)) z = { 0, 0 };
        epp_res[5] = 7u;
        __asm__ volatile("cli; lidt %0; int3" :: "m"(z) : "memory");
    } else if (r == 4u && epp_pg) { epp_res[5] = 4u; ((void (*)(void))(epp_pg + 0x100u))(); }
    else if (r == 5u && epp_pg) { epp_res[5] = 5u; __asm__ volatile("jmp *%1" :: "a"(epp_pg), "r"(epp_pg + 0x200u)); }
}
