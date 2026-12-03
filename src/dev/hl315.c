/* hl315.c - #315: hot-loop profile of the culler and the GEAA passes on hardware (D-proc-108). FLIGHTREC builds only (telem / study): #included by telem.c; every site
 * (HL_SCOPE / HL_GATE in src/helpers.h) is empty in the other flavours, so the release has none of it (0 B).
 * What it measures: EXCLUSIVE regions (a stack: the time and the two P6 counters between two switches go to the region on top), per call count n, TSC cycles c (native, raw
 * rdtsc: no slow-down point), and the deltas of PMC0 / PMC1 (RDPMC). The two counters carry an EVENT PAIR (hl_ev) that rotates every frame inside ONE recording (never compare
 * across recordings, #303): PMC0 = the pair's event, PMC1 = its second event (INST_RETIRED in most pairs). Taking PMC0 from the slow-down model (62_telem.asm
 * telem_pmc_init: L2_LINES_IN) is the job's call: it sets g_slow_pm 1000 (model off) for the run and hl_cmd 2 / the job's restore puts EvtSel0 / 1 back.
 * Hot per-call leaves (tri_hidden0 / tri_exact / raster / sems_projx) are GATED (helpers.h HL_GATE): only every (hl_gmask + 1)-th call is measured; hl_gc / hl_gs count all /
 * measured calls and hl_lcs[leaf][parent] the exclusive cycles each leaf spent under each parent, so the host can scale the leaf by gc / gs and take (gc / gs - 1) x that out
 * of the parent (which holds the unmeasured calls' time).
 * PC: poke hl_cmd = 1 (allocate, measure the scope overhead, run the event self test, program pair 0) / 2 (put EvtSel0 / 1 back); hl_state (0 off, 1 armed, 0xE.. refused).
 * hl_run = 1 clears and records from the next Present: one row per Present, HL_CAP rows (hl_nf, hl_rs 1 recording / 2 full), hl_run = 0 stops.
 * Block at *hl_buf (u32 words): rows [HL_CAP x HL_ROW], then sums [HL_NP][HL_N][HL_SW], then frames per pair [HL_NP], then the self test [HL_NP][4].
 * Row: [0] Present counter, [1] TSC cycles since the previous row, [2] pair, [3 .. 3 + HLG_N) gate calls, then gate measured calls, then n[HL_N], then c[HL_N].
 * Sum (per pair and region): n, c lo / hi, PMC0 lo / hi, PMC1 lo / hi. Self test per pair: PMC0 and PMC1 over workload A (1000 x { x87 fmul, addps, paddw + emms, a
 * dword load across an 8 B boundary, one taken loop branch }) then workload B (a 512 KB read sweep, one dword per 32 B line = 16384 lines).
 * hl_calw = cycles one empty scope pair costs (wall, 256 pairs), hl_calv = what the regions see of it. Cost: off one load and a branch per scope; on ~hl_calw cycles per measured scope.
 * Everything runs on the game thread (telem_net_tick polls it once per Present). */
#define HL_DEP 16u
#define HL_NP 11u
#define HL_CAP 1536u
#define HL_SW 7u
#define HL_ROW (3u + 2u * HLG_N + 2u * HL_N)
#define HL_SUM0 (HL_CAP * HL_ROW)
#define HL_PF0 (HL_SUM0 + HL_NP * HL_N * HL_SW)
#define HL_ST0 (HL_PF0 + HL_NP)
#define HL_WORDS (HL_ST0 + HL_NP * 4u)

u32 hl_on, hl_gate[HLG_N], hl_gmask[HLG_N] = { 7u, 7u, 7u, 0u }, hl_gc[HLG_N], hl_gs[HLG_N];
u32 hl_cmd, hl_run, hl_state, hl_nf, hl_rs, hl_pair, hl_bad, hl_ovf, hl_calw, hl_calv;
u32 *hl_buf;
static u32 hl_dep, hl_t, hl_a, hl_b, hl_last, hl_first;
static u8 hl_stk[HL_DEP];
static u32 hl_acc[HL_DEP], hl_n[HL_N], hl_c[HL_N], hl_p0[HL_N], hl_p1[HL_N];
u32 hl_lcs[8][HL_N + 1u];                       /* leaf (hl_leaf) x parent region (HL_N = none): the leaf's exclusive cycles under it */
/* event pairs {PMC0 event | umask << 8, PMC1 event | umask << 8}; verified on the console by the self test (hl_buf + HL_ST0), codes from the P6 / Pentium III event list:
 * 0x45 DCU_LINES_IN, 0x24 L2_LINES_IN, 0x60 BUS_REQ_OUTSTANDING, 0xA2 RESOURCE_STALLS, 0xC5 BR_MISS_PRED_RETIRED, 0xC4 BR_INST_RETIRED, 0xC1 FLOPS (PMC0 only),
 * 0xD8 EMON_KNI_INST_RETIRED (SSE), 0xCE MMX_INSTR_RET, 0x05 MISALIGN_MEM_REF, 0x43 DATA_MEM_REFS, 0x48 DCU_MISS_OUTSTANDING, 0xC2 UOPS_RETIRED, 0x81 IFU_IFETCH_MISS, 0x79 CPU_CLK_UNHALTED */
static const u16 hl_ev[HL_NP][2] = {
    { 0x45, 0xC0 }, { 0x24, 0xC0 }, { 0x60, 0xC0 }, { 0xA2, 0xC0 }, { 0xC5, 0xC4 }, { 0xC1, 0xC0 }, { 0xD8, 0xCE }, { 0x05, 0xC0 }, { 0x43, 0x48 }, { 0xC2, 0xC0 }, { 0x81, 0x79 } };
static const u8 hl_leaf[HL_N] = { [HL_TRIPRE] = 1, [HL_TRIEX] = 2, [HL_TRIEXR] = 3, [HL_RAS] = 4, [HL_G_SPROJ] = 5 };   /* 0 = not a gated leaf; index + 1 into hl_lcs */

/* (the "memory" clobbers keep the compiler from moving the reads across the calls and stores they bracket) */
static inline u32 hl_tsc(void) { u32 lo, hi; __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi) :: "memory"); return lo; }
static inline u32 hl_rdpmc(u32 n) { u32 lo, hi; __asm__ volatile("rdpmc" : "=a"(lo), "=d"(hi) : "c"(n) : "memory"); return lo; }
__attribute__((noinline, target("general-regs-only"))) u32 hl_push(u32 id)
{
    u32 fl = fr_lock(), t = hl_tsc(), a = hl_rdpmc(0), b = hl_rdpmc(1);   /* (IF off: the clock ISR and DPCs open regions too (dev_begin) and must not run inside this) */
    if (hl_dep) { u32 k = hl_stk[hl_dep - 1u], d = t - hl_t; hl_c[k] += d; hl_acc[hl_dep - 1u] += d; hl_p0[k] += a - hl_a; hl_p1[k] += b - hl_b; }
    if (hl_dep >= HL_DEP) { hl_ovf++; fr_unlock(fl); return 0; }            /* too deep: not opened, its time stays with the parent */
    hl_acc[hl_dep] = 0; hl_stk[hl_dep++] = (u8)id; hl_n[id]++;
    hl_t = hl_tsc(); hl_a = hl_rdpmc(0); hl_b = hl_rdpmc(1);   /* the baseline after this bookkeeping: it is in no region */
    fr_unlock(fl);
    return 1;
}
__attribute__((noinline, target("general-regs-only"))) void hl_pop(void)
{
    u32 fl = fr_lock(), t = hl_tsc(), a = hl_rdpmc(0), b = hl_rdpmc(1), k, d;
    if (!hl_dep) { fr_unlock(fl); return; }
    k = hl_stk[--hl_dep]; d = t - hl_t;
    hl_c[k] += d; hl_acc[hl_dep] += d; hl_p0[k] += a - hl_a; hl_p1[k] += b - hl_b;
    if (hl_leaf[k]) hl_lcs[hl_leaf[k] - 1u][hl_dep ? hl_stk[hl_dep - 1u] : HL_N] += hl_acc[hl_dep];
    hl_t = hl_tsc(); hl_a = hl_rdpmc(0); hl_b = hl_rdpmc(1);
    fr_unlock(fl);
}
static void hl_prog(u32 p)                      /* EvtSel1 first; EvtSel0's enable bit serves both counters */
{
    __asm__ volatile("wrmsr" : : "c"(0x187u), "a"(0x00030000u | hl_ev[p][1]), "d"(0u));
    __asm__ volatile("wrmsr" : : "c"(0x186u), "a"(0x00430000u | hl_ev[p][0]), "d"(0u));
}
static void hl_zero(void)
{
    u32 i, j;
    for (i = 0; i < HL_N; i++) { hl_n[i] = 0; hl_c[i] = 0; hl_p0[i] = 0; hl_p1[i] = 0; }
    for (i = 0; i < HLG_N; i++) { hl_gc[i] = 0; hl_gs[i] = 0; hl_gate[i] = 0; }
    for (i = 0; i < 8u; i++) for (j = 0; j <= HL_N; j++) hl_lcs[i][j] = 0;
}                                               /* (the stack depth is kept: telem_net_tick's own dev scope is open while hl_frame runs) */
static void hl_flush(void)                      /* book the slice since the last switch to the region on top, without closing it */
{
    u32 fl = fr_lock(), t = hl_tsc(), a = hl_rdpmc(0), b = hl_rdpmc(1);
    if (hl_dep) { u32 k = hl_stk[hl_dep - 1u], d = t - hl_t; hl_c[k] += d; hl_acc[hl_dep - 1u] += d; hl_p0[k] += a - hl_a; hl_p1[k] += b - hl_b; }
    hl_t = hl_tsc(); hl_a = hl_rdpmc(0); hl_b = hl_rdpmc(1);
    fr_unlock(fl);
}
static u32 hl_wla(volatile u8 *buf)             /* workload A (buf: 32 B aligned, 40 B) */
{
    u32 i;
    for (i = 0; i < 1000u; i++)
        __asm__ volatile("fld1\n\tfmul %%st(0), %%st(0)\n\tfstp %%st(0)\n\t"
                         "addps %%xmm0, %%xmm1\n\t"
                         "paddw %%mm0, %%mm1\n\temms\n\t"
                         "movl 30(%0), %%eax\n\t"
                         : : "r"(buf) : "eax", "memory", "st", "mm0", "mm1", "xmm0", "xmm1");
    return i;
}
static void hl_selftest(void)
{
    u32 p, i, *st = hl_buf + HL_ST0, sum = 0; volatile u8 *wb = (volatile u8 *)(((u32)hl_buf + 31u) & ~31u);
    for (p = 0; p < HL_NP; p++) {
        u32 a0, b0, a1, b1;
        hl_prog(p);
        a0 = hl_rdpmc(0); b0 = hl_rdpmc(1);
        hl_wla(wb + 64);
        a1 = hl_rdpmc(0); b1 = hl_rdpmc(1);
        st[4u * p] = a1 - a0; st[4u * p + 1u] = b1 - b0;
        a0 = hl_rdpmc(0); b0 = hl_rdpmc(1);
        for (i = 0; i < 16384u; i++) sum += *(volatile const u32 *)(wb + 32u * i);
        a1 = hl_rdpmc(0); b1 = hl_rdpmc(1);
        st[4u * p + 2u] = a1 - a0; st[4u * p + 3u] = b1 - b0;
    }
    if (sum == 0xFFFFFFFFu) st[0] = 0;
}
static void hl_calibrate(void)
{
    u32 i, t0, t1;
    hl_zero(); hl_dep = 0; hl_on = 1;
    t0 = hl_tsc();
    hl_push(HL_CAL);
    for (i = 0; i < 256u; i++) { hl_push(HL_CAL); hl_pop(); }
    hl_pop();
    t1 = hl_tsc();
    hl_on = 0;
    hl_calw = (t1 - t0) / 256u; hl_calv = hl_c[HL_CAL] / 256u;
    hl_zero();
}
static void hl_service(void)
{
    u32 cmd = hl_cmd;
    hl_cmd = 0;
    if (cmd == 1u && hl_state != 1u) {
        extern u32 seam_pmc;                      /* SEAM's own counter reads (sem_pmframe reprograms EvtSel1): one programmer at a time */
        if (seam_pmc) { hl_state = 0xE0000002u; return; }
        if (!hl_buf) { hl_buf = EXALLOC(HL_WORDS * 4u); if (!hl_buf) { hl_state = 0xE0000001u; return; } }
        hl_calibrate(); hl_selftest(); hl_prog(0); hl_state = 1;
    } else if (cmd == 2u && hl_state == 1u) {
        __asm__ volatile("wrmsr" : : "c"(0x187u), "a"(0x00030060u), "d"(0u));   /* telem_pmc_init's values */
        __asm__ volatile("wrmsr" : : "c"(0x186u), "a"(0x00430024u), "d"(0u));
        hl_state = 0; hl_run = 0; hl_on = 0;
    }
}
static void hl_add64(u32 *w, u32 d) { u32 o = w[0]; w[0] = o + d; if (w[0] < o) w[1]++; }
/* once per Present, after the service: start / stop / close the row of the frame that just ended and rotate the event pair */
static void hl_frame(void)
{
    u32 *r, *s, i, now;
    if (hl_cmd) hl_service();
    if (!hl_run || hl_state != 1u) { hl_on = 0; hl_rs = 0; for (i = 0; i < HLG_N; i++) hl_gate[i] = 0; return; }
    if (!hl_rs) {                                                         /* start: clear; the frame under way is dropped */
        u32 *pf = hl_buf + HL_PF0;
        hl_zero(); hl_nf = 0; hl_pair = 0; hl_bad = 0; hl_ovf = 0; hl_rs = 1; hl_first = 1;
        for (i = 0; i < HL_NP * HL_N * HL_SW; i++) hl_buf[HL_SUM0 + i] = 0;
        for (i = 0; i < HL_NP; i++) pf[i] = 0;
        hl_prog(0); hl_on = 1; return;
    }
    if (hl_rs != 1u) return;
    now = hl_tsc();
    if (hl_first) { hl_first = 0; hl_zero(); hl_flush(); hl_last = now; return; }
    hl_flush();
    if (hl_dep > 1u || (hl_dep == 1u && hl_stk[0] != HL_DEV)) { hl_bad++; hl_dep = 0; }   /* (one open scope is right: telem_net_tick's dev scope) */
    r = hl_buf + hl_nf * HL_ROW;
    r[0] = telem_presents; r[1] = now - hl_last; r[2] = hl_pair;
    for (i = 0; i < HLG_N; i++) { r[3u + i] = hl_gc[i]; r[3u + HLG_N + i] = hl_gs[i]; }
    s = hl_buf + HL_SUM0 + hl_pair * HL_N * HL_SW;
    for (i = 0; i < HL_N; i++, s += HL_SW) {
        r[3u + 2u * HLG_N + i] = hl_n[i]; r[3u + 2u * HLG_N + HL_N + i] = hl_c[i];
        if (!hl_n[i]) continue;
        s[0] += hl_n[i]; hl_add64(s + 1, hl_c[i]); hl_add64(s + 3, hl_p0[i]); hl_add64(s + 5, hl_p1[i]);
    }
    hl_buf[HL_PF0 + hl_pair]++;
    {   /* the gate counts and the leaf cycles (lcs) are summed over the run by the job from the rows; lcs is read raw at the end */
        for (i = 0; i < HL_N; i++) { hl_n[i] = 0; hl_c[i] = 0; hl_p0[i] = 0; hl_p1[i] = 0; }
        for (i = 0; i < HLG_N; i++) { hl_gc[i] = 0; hl_gs[i] = 0; }
    }
    hl_pair = hl_pair + 1u == HL_NP ? 0u : hl_pair + 1u;
    hl_prog(hl_pair);
    hl_last = hl_tsc();
    if (++hl_nf >= HL_CAP) { hl_rs = 2; hl_on = 0; }
}
