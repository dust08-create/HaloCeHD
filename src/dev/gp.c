// Included by dev builds (TELEM), from telem.c just before prof.c.
/* gp.c - #768 (probe P8 of #763): MEASURE the longest stall of each heartbeat the L2 clock-ISR watchdog will watch. Measure only: it never acts, resets or patches anything.
 * Dev flavour only (release and playtest 0 bytes). All storage is static in the dev image (no allocation, no lock, no game call).
 *
 * Hook: IDT[0x30] (the 1 kHz clock, the same vector prof.c samples). gp_boot (kernel_init, one call in pf_pmc_boot after rl_boot) points the gate at gp_isr and keeps the kernel's handler in
 * gp_orig (gp_isr ends with jmp *gp_orig, stack untouched). prof.c chains behind it: prof_check accepts old == gp_isr, so prof_req=1 / 2 keep working on top of this hook.
 * Four heartbeats, all watched from the ISR (no call site in the game, no asm change):
 *   0 CLK   the gap between two clock ISRs (an IF=0 stretch, an SMM-like stall)
 *   1 PRES  telem_presents changes (telem_net_tick: every Present, menus and loads too)
 *   2 TICK  pf_t0[PQ_TICK] changes (the dev-only fa_s_tick thunk stamps it at the start of every game tick; menus and loads: no ticks, see gp_cnt)
 *   3 SND   pf_t0[PQ_SND] changes (the gameplay sound update 0x28320, same thunk; in-game only)
 * Per ISR: one rdtsc, then for each heartbeat age = now - last change (this is the gap if the heartbeat just came, the growing stall if not), kept as the maximum per PHASE with the
 * interrupted EIP at that moment. Units: TSC cycles >> 10 (733.33 MHz: one unit = 1.396 us; ms = unit * 1024 / 733333). Cost: about 70 instructions per ms (measured on hardware: see #768).
 * PHASE: the PC pokes gp_ph (0..15, 0 = boot: from kernel_init until the first poke, so the gap before the first Present after a relaunch lands in row 0). On a phase change the last-change
 * stamps restart, so a stall is attributed to the phase it was seen in. gp_cnt[ph][hb] = beats seen in the phase (0 = the heartbeat does not run there: its max is only the phase length), gp_n[ph] = ISR calls.
 * PC cells (poke gp_req last): 1 = clear all rows, 2 = unhook (restore gp_orig; REQUIRED before xbx relaunch if the new boot reports gp_err 1 / 5: the IDT may outlive the quick reboot), 3 = hook again.
 * gp_err: 1 clock handler not in the kernel (a stale hook of an earlier boot: gp_old), 3 gate type unexpected, 5 handler is gp_isr already (stale, same build), 6 unhook / hook refused (prof hook on).
 * SIMD: none (general registers only, no x87, no MMX / SSE: the ISR interrupts any thread). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os,no-tree-vectorize")
#define GP_PH 16u
#define GP_HB 4u
#define GP_UNIT 10u                                  /* cycles >> 10 */
u32 gp_max[GP_PH][GP_HB], gp_cnt[GP_PH][GP_HB], gp_eip[GP_PH][GP_HB];
u32 gp_n[GP_PH];
typedef unsigned long long gp_u64;
gp_u64 gp_last[GP_HB];                               /* TSC at the last change of each heartbeat (peekable: a hang is now - last) */
gp_u64 gp_now;                                       /* TSC of the last ISR (the high word counts the 32-bit wraps seen by the ISR, so a gap up to 5.8 s per ISR is exact) */
static u32 gp_hi;
static gp_u64 gp_clock(void)
{
    u32 lo = pf_now();
    if (lo < (u32)gp_now) gp_hi++;
    return ((gp_u64)gp_hi << 32) | lo;
}
u32 gp_seen[GP_HB];
u32 gp_cy_sum, gp_cy_max;                            /* cycles spent in gp_tick: sum over gp_ticks calls, and the worst one */
u32 gp_ph, gp_phs, gp_req, gp_err, gp_inst, gp_orig, gp_old, gp_gate, gp_ticks;
extern u32 telem_presents;
extern u32 pf_t0[];
void gp_isr(void);
void gp_tick(u32 eip) __attribute__((used, noinline));
__asm__(".text\n.globl gp_isr\ngp_isr:\n"
        "    pushl %eax\n    pushl %ecx\n    pushl %edx\n"
        "    pushl 12(%esp)\n    call gp_tick\n    addl $4, %esp\n"          /* the interrupted EIP: below our 3 pushes */
        "    popl %edx\n    popl %ecx\n    popl %eax\n"
        "    jmp *gp_orig\n");
void gp_tick(u32 eip)
{
    gp_u64 now;
    u32 v[GP_HB], i, ph = gp_ph & (GP_PH - 1u);
    now = gp_clock();
    gp_ticks++;
    v[0] = gp_ticks; v[1] = telem_presents; v[2] = pf_t0[PQ_TICK]; v[3] = pf_t0[PQ_SND];
    if (ph != gp_phs) {                                /* new phase: every stall is measured from here */
        gp_phs = ph;
        for (i = 0; i < GP_HB; i++) { gp_last[i] = now; gp_seen[i] = v[i]; }
    }
    gp_n[ph]++;
    for (i = 0; i < GP_HB; i++) {
        u32 d = (u32)((now - gp_last[i]) >> GP_UNIT);
        if (d > gp_max[ph][i]) { gp_max[ph][i] = d; gp_eip[ph][i] = eip; }
        if (v[i] != gp_seen[i]) { gp_seen[i] = v[i]; gp_last[i] = now; gp_cnt[ph][i]++; }
    }
    gp_now = now;
    i = pf_now() - (u32)now;                           /* the cost of this call (the C body; the 3 pushes, call and jmp of gp_isr add about 12 cycles) */
    gp_cy_sum += i; if (i > gp_cy_max) gp_cy_max = i;
}
struct gp_idtr { u16 lim; u32 base; } __attribute__((packed));
void gp_set(u8 *e, u32 h)                  /* the gate's handler offset, interrupts off */
{
    u32 fl;
    __asm__ volatile ("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
    *(u16 *)e = (u16)h; *(u16 *)(e + 6) = (u16)(h >> 16);
    __asm__ volatile ("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
}
static u8 *gp_gate_read(u32 *old)                   /* the clock gate and the handler it points at */
{
    struct gp_idtr r; u8 *e;
    __asm__ volatile ("sidt %0" : "=m"(r));
    e = (u8 *)r.base + 0x30u * 8u;
    *old = (u32)*(u16 *)e | ((u32)*(u16 *)(e + 6) << 16);
    gp_gate = *(u32 *)(e + 4) & 0xFFFFu;
    return e;
}
static void gp_hook(void)                           /* gp_err set when the gate is not the kernel's present 32-bit interrupt gate */
{
    u32 old, i; u8 *e = gp_gate_read(&old);
    gp_old = old;
    if (old == (u32)gp_isr) { gp_err = 5; return; }
    if (old < 0x80010000u || old >= 0x80200000u) { gp_err = 1; return; }
    if ((gp_gate & 0x9F00u) != 0x8E00u) { gp_err = 3; return; }
    gp_err = 0; gp_orig = old;
    gp_now = pf_now();
    gp_phs = gp_ph & (GP_PH - 1u);
    for (i = 0; i < GP_HB; i++) { gp_last[i] = gp_now; gp_seen[i] = 0; }
    gp_seen[1] = telem_presents; gp_seen[2] = pf_t0[PQ_TICK]; gp_seen[3] = pf_t0[PQ_SND];
    gp_set(e, (u32)gp_isr);
    gp_inst = 1;
}
/* kernel_init (pf_pmc_boot, after rl_boot): the recording starts here, so the gap before the first Present of a boot is row 0 */
void gp_boot(void)
{
    gp_hook();
}
/* telem_net_tick, game thread, when gp_req is set */
void gp_service(void)
{
    u32 q = gp_req, old, i, fl; u8 *e;
    gp_req = 0;
    if (q == 1u) {
        __asm__ volatile ("pushfl\n\tpopl %0\n\tcli" : "=r"(fl) :: "memory");
        for (i = 0; i < GP_PH * GP_HB; i++) { (&gp_max[0][0])[i] = 0; (&gp_cnt[0][0])[i] = 0; (&gp_eip[0][0])[i] = 0; }
        for (i = 0; i < GP_PH; i++) gp_n[i] = 0;
        gp_phs = 0xFFu;                                /* restamps on the next ISR */
        __asm__ volatile ("pushl %0\n\tpopfl" :: "r"(fl) : "memory", "cc");
    } else if (q == 2u && gp_inst) {
        e = gp_gate_read(&old);
        if (old != (u32)gp_isr) { gp_err = 6; return; }   /* prof's hook is on top: prof_req=2 first */
        gp_set(e, gp_orig); gp_inst = 0;
    } else if (q == 3u && !gp_inst) {
        gp_hook();
    }
}
#pragma GCC pop_options
