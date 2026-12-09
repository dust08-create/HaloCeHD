/* ep_probe.c - #660 (#659): hardware probe for "can the Encode Processor (EP) be a watchdog". TELEM builds only (telem / study / ptagent); the release has none of it (0 B).
 * The EP itself is driven from the PC with xbx peek / poke (MMIO 0xFE85xxxx is reachable by the xl ops; tools/dsp/*.asm, epload.sh). This file only adds the CPU-side
 * drills that need code on the console: poke epp_req (then epp_arg first), the request runs once on the game thread from dk_tick, the answers are in epp_res[].
 *   1 = bounded interrupts-off spin of epp_arg ms (default 2000; keep it under hang_s): epp_res[0..1] = EP counters (P:0xFF hook counter, P:7 stock frame counter) before,
 *       [2..3] = the same after, [4] = TSC lo delta, [5] = request done (1). The EP frames that ran meanwhile = the EP kept going through a CPU lock.
 *   2 = triple fault on purpose (null IDT limit, int3): does the console reset by itself? [5] = 2 is stored before it (peek after a reset shows what ran).
 *   3 = interrupts-off spin forever (a real lock; needs a power cycle).
 * Nothing here touches the release image or a game structure. */
#define EPP_P(i) (((volatile u32 *)0xFE85A000u)[i])
u32 epp_req, epp_arg, epp_res[8];
/* Recovery drills (the EP overwrites the code of a locked CPU, see tools/dsp/ep_c.asm; the owner is at the console):
 *   4 = interrupts off, then the literal spin "jmp $" (EB FE) at epp_j1l. The EP overwrites those two bytes with nops; the code after them is jmp *hg_reset (smc_reset_polled).
 *       Success = the CPU leaves a tight loop it never has to refetch, and the console resets by itself.
 *   5 = interrupts off, then a flag poll: spin while epp_pf[1] == 0, then jmp *epp_pf[0]. The EP writes the target (hg_reset's value) and then the flag.
 * Both cells are reached by the EP through a scratch scatter-gather entry aimed at their physical page (the image is identity mapped; the host checks it first). */
u32 epp_pf[2] __attribute__((aligned(8)));
void epp_j1(void);
void epp_j2(void);
__asm__(".text\n.balign 4\n.globl epp_j1\nepp_j1:\n cli\n nop\n nop\n nop\n.globl epp_j1l\nepp_j1l:\n .byte 0xEB, 0xFE\n jmp *hg_reset\n"
        ".balign 4\n.globl epp_j2\nepp_j2:\n cli\n1: cmpl $0, epp_pf+4\n je 1b\n jmp *epp_pf\n");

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
void ep_run(void)
{
    u32 r = epp_req;
    if (!r) return;
    epp_req = 0;
    if (r == 1u) { epp_spin(epp_arg ? epp_arg : 2000u); epp_res[5] = 1u; }
    else if (r == 2u) {
        struct { u16 lim; u32 base; } __attribute__((packed)) z = { 0, 0 };
        epp_res[5] = 2u;
        __asm__ volatile("cli; lidt %0; int3" :: "m"(z) : "memory");
    } else if (r == 3u) { epp_res[5] = 3u; __asm__ volatile("cli"); for (;;) __asm__ volatile("" ::: "memory"); }
    else if (r == 4u) { epp_res[5] = 4u; epp_j1(); }
    else if (r == 5u) { epp_res[5] = 5u; epp_j2(); }
}
