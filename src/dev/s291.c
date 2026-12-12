/* s291.c - #291 (#218 S0): inventory of the node-matrix consumers, per frame, on hardware. TELEM builds only: #included by telem.c; the release and
 * playtest flavours have none of it (the sites in interp.c, tick.c, occ_objects.c, seam_skin.c are S291_* macros, empty without TELEM: helpers.h).
 * Measures, per Present, the calls and the native TSC cycles (raw rdtsc, no slow-down point; NMC is nmx_wrap's own region clock) of
 *   nmx_pre / nmx_post and the 0x8DDF0 computation itself (nmx_wrap's own clock) = the node-matrix build via 0x8FC07,
 *   ip_tick / ip_begin / ip_end (interp.c), occ_part (the culler's CV_PART path) and its Newton sqrt loop alone (S1),
 *   sems_draw's setup (SW_KSET: node compositions + the face pass), sems_projx (SK_PROJ), sems_exact (the SK_FACEX path, inclusive of its projections),
 *   stock 0x7E530 (5 call sites, patched at run time like psub.c: stub = naked C, bytes read and matched before any write),
 * plus counts: objects without an animation graph (object +0x7C == -1), nmx exact skips, ip_begin's objects / nodes and the share whose nodes 0x8DDF0 did not
 * rewrite since the last render (A3), sems_draw's node-block memo hits (A2: last key / any earlier key of the frame).
 * PC: poke s291_cmd = 1 (allocate the ring, calibrate, patch the 0x7E530 call sites) / 2 (put the bytes back); peek s291_state (0 off, 1 armed, 0xE000000n a site
 * did not match, nothing written, 0xF000000n read-back failed). s291_run = 1 clears and records from the next frame end on, one row of S9_REC words per
 * Present until S9_CAP (256) rows (s291_nf, s291_rs 1 recording / 2 full), s291_run = 0 stops. Row: [0] Present counter, [1] TSC cycles since the previous row,
 * [2..] s291_n[S9_N], then s291_c[S9_N], then s291_x[S9X_N] (helpers.h enums), 4 B each, at *s291_buf. s291_cal / s291_calt = cycles one empty scope adds inside its
 * own interval / in all (256-scope loop at arm). Cost: off, one load + branch per site; on, two rdtsc + two adds per scope.
 * Everything runs on the game thread (telem_net_tick polls it once per Present). */
#define S9_CAP 256u
#define S9_REC (2u + 2u * S9_N + S9X_N)

u32 s291_cmd, s291_run, s291_state, s291_nf, s291_rs, s291_first, s291_cal, s291_calt, s291_narm;
u32 *s291_buf;                              /* S9_CAP rows of S9_REC words (extended pool) */
u32 s291_t7, s291_ctx7, s291_tgt7 = 0x7E530u;   /* the stub's temporaries and the stock callee */
static u32 s9_last;
static const u32 s9_site[5] = { 0x666D1u, 0x66856u, 0x6F7C0u, 0x74CCBu, 0xA2918u };   /* the CALL 0x7E530 sites (re/names.tsv q_update_vertex_shader_constants callers) */

/* CALL 0x7E530 (ESI = ctx {node array, u16 count at +4}; the callee has no stack arguments): time it (native), count it per call site (the return address), keep every register */
__attribute__((naked)) void s291_s7e(void)
{
    __asm__("pushl %eax\n\t"
            "pushl %edx\n\t"
            "movl %esi, s291_ctx7\n\t"
            "rdtsc\n\t"
            "movl %eax, s291_t7\n\t"
            "popl %edx\n\t"
            "popl %eax\n\t"
            "call *s291_tgt7\n\t"
            "pushal\n\t"
            "rdtsc\n\t"
            "subl s291_t7, %eax\n\t"
            "pushl %eax\n\t"
            "pushl 36(%esp)\n\t"
            "call s291_s7e_c\n\t"
            "addl $8, %esp\n\t"
            "popal\n\t"
            "ret");
}
__attribute__((used, noinline, target("general-regs-only"))) void s291_s7e_c(u32 ra, u32 cyc)
{
    u32 i;
    if (!s291_on) return;
    s291_n[S9_S7E]++; s291_c[S9_S7E] += cyc;
    for (i = 0; i < 5u; i++) if (ra == s9_site[i] + 5u) { s291_x[S9X_SITE0 + i]++; break; }
    s291_x[S9X_S7ENODES] += *(volatile u16 *)(s291_ctx7 + 4u);
}

struct s9_patch { u32 va, stock, mod; };
static void s9_patches(struct s9_patch *p)
{
    u32 i;
    for (i = 0; i < 5u; i++) { p[i].va = s9_site[i] + 1u; p[i].stock = 0x7E530u - (s9_site[i] + 5u); p[i].mod = (u32)s291_s7e - (s9_site[i] + 5u); }
}
static void s9_store(const struct s9_patch *p, u32 to_mod)
{
    u32 i, cr0, fl;
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 5u; i++) *(volatile u32 *)p[i].va = to_mod ? p[i].mod : p[i].stock;
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
}
static void s9_zero(void)
{
    u32 i;
    for (i = 0; i < S9_N; i++) { s291_n[i] = 0; s291_c[i] = 0; }
    for (i = 0; i < S9X_N; i++) s291_x[i] = 0;
    for (i = 0; i < sizeof s291_mod; i++) s291_mod[i] = 0;
    s291_mn = 0; s291_mlast = 0xFFFFFFFFu;
    i303_zero();
}
static void s9_calibrate(void)
{
    u32 i, t;
    s9_zero(); s291_on = 1;
    t = rdtsc32();
    for (i = 0; i < 256u; i++) { S291_SCOPE(S9_CAL); }
    s291_calt = (rdtsc32() - t) / 256u;
    s291_on = 0;
    s291_cal = s291_c[S9_CAL] / 256u;
    s9_zero();
}
static void s291_service(void)
{
    struct s9_patch p[5];
    u32 cmd = s291_cmd, i, want;
    s291_cmd = 0;
    if (cmd != 1 && cmd != 2) return;
    s9_patches(p);
    if ((cmd == 1) == (s291_state == 1)) return;                         /* already there */
    if (s291_state > 1) s291_state = 0;                                  /* an old refusal: try again */
    want = cmd == 1;
    if (want) {                                                          /* the counters work without the 0x7E530 patch: buffer and calibration first */
        if (!s291_buf) {
            s291_buf = EXALLOC(S9_CAP * (S9_REC + I3_REC) * 4u);          /* + #303's rows (src/dev/i303.c) behind the S9_CAP rows: one dump */
            if (!s291_buf) { s291_state = 0xE0000000u | 0xFEu; return; }
            i303_buf = s291_buf + S9_CAP * S9_REC;
        }
        if (!s291_calt) s9_calibrate();
    }
    for (i = 0; i < 5u; i++)                                             /* all stock (or all ours) bytes must be there before one is written */
        if (!tl_readable(p[i].va - 1u, 5) || *(volatile u8 *)(p[i].va - 1u) != 0xE8u ||            /* the CALL opcode too, not only its rel32 */
            *(volatile u32 *)p[i].va != (want ? p[i].stock : p[i].mod)) { s291_state = 0xE0000000u | (i + 1u); return; }
    s9_store(p, want);
    for (i = 0; i < 5u; i++) if (*(volatile u32 *)p[i].va != (want ? p[i].mod : p[i].stock)) { s291_state = 0xF0000000u | (i + 1u); return; }
    s291_state = want; i303_pmc1(want ? 0x45u : 0x60u); if (want) s291_narm++; else { s291_run = 0; s291_on = 0; }
}
/* once per Present, after the service: start / stop / close the row of the frame that just ended */
static void s291_frame(void)
{
    u32 *r, i, now;
#ifndef DETCTR
    s291_cmd = 0; s291_run = 0;                                          /* #779: the #291 study needs the hooks of a --det-ctr build; off here (s291_state stays 0) */
#endif
    if (s291_cmd) s291_service();
    if (!s291_run) { s291_on = 0; s291_rs = 0; return; }
    if (!s291_rs) {                                                      /* start: clear; the frame under way is dropped (its counters are partial) */
        if (!s291_buf) { s291_run = 0; return; }
        s9_zero(); s291_nf = 0; s291_rs = 1; s291_first = 1; s291_on = 1; return;
    }
    if (s291_rs != 1) return;
    now = rdtsc32();
    if (s291_first) { s291_first = 0; s9_zero(); s9_last = now; return; }
    s291_x[S9X_GOVCPU] = gov_last_cpu; s291_x[S9X_GOVGPU] = gov_last_gpu; s291_x[S9X_GOVTGT] = gov_last_target;
    r = s291_buf + s291_nf * S9_REC;
    r[0] = telem_presents; r[1] = now - s9_last;
    for (i = 0; i < S9_N; i++) { r[2u + i] = s291_n[i]; r[2u + S9_N + i] = s291_c[i]; }
    for (i = 0; i < S9X_N; i++) r[2u + 2u * S9_N + i] = s291_x[i];
    i303_row(s291_nf);
    s9_zero();
    s9_last = rdtsc32();
    if (++s291_nf >= S9_CAP) { s291_rs = 2; s291_on = 0; }
}
