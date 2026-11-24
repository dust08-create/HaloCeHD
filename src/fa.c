/* fa.c - FRAME-TIME ATTRIBUTION (#included by occ.c before gov.c; docs/modules/dev.md).
 *
 * The frame's CPU busy time (gov_frame's cpu_us = frame TSC - every wait booked in
 * g_wait_all, incl. dev CPU) is split into BUCKETS, each in us per frame:
 *
 *   THUNK SITES (one rdtsc pair each, fa_pre / fa_post below): a stock CALL rel32 is re-pointed at a 19 B stub fa_s_<name>
 *   (push idx; call fa_pre; call <stock callee>; push idx; jmp fa_post). The callee sees the caller's registers, EFLAGS and stack
 *   arguments unchanged (cdecl or stdcall: the stub parks the caller's return address in fa_ret[idx] and re-uses the call), and
 *   EAX / ECX / EDX / EFLAGS of the callee reach the caller. A bucket is NET of the waits booked inside it (g_wait_all delta: GPU
 *   waits, and in dev flavours dev scopes - the flight recorder, the study thunks), like cpu_us. One stub per (site,
 *   bucket); sites of different buckets may nest (the tick's sites are inside TICK), the same site may not recurse (none does).
 *   COARSE (every flavour; the governor's inputs):
 *     TICK  Halo's game tick 0x109760, all ticks of the frame (ip_tick_wrap's tail; the interpolation snapshot before it is IP)
 *     AI    ai_update 0x14A162 @0x109793 (inside TICK)
 *     OBJ   objects_update 0x900E0 @0x1097E9 (inside TICK: per-type update = movement physics + collision, node matrices,
 *           attachments)
 *     FXF   the per-frame effects / particles update 0x108FD0 @0xFAB5D (real dt; contains particles_update 0x10E7A0 = gov_cyc_ptl)
 *     SEAM  the GEAA hook seam_post (40_gpu_timing gm_post; incl. the contrast service sc_post). The model RECORD path at
 *           render_objects time is not in it (it is render CPU: REST; telem: SREC)
 *   FINE (TELEM: telem / study / ptagent): every other call of the tick + the main-loop updates:
 *     C87 0x1AD88 (FPU control word), OFL 0x108A10 (object flags pass), TMR 0x108810 (game timers), PLYB 0xF73F0 (players before
 *     the game, incl. update_client_queues = network client input), FXT 0x1138B0 (effects tick, the 'effect' array), PCTL 0xF7C40
 *     (player control), FP 0xD8BC0 (first-person weapons), ENG 0x107CB0 (game engine), HS 0xE7140 (hs_update: scripts), OLST
 *     0x119460 (object list pass), PLYA 0xF5BF0 (players after the game), HUD 0xE2A00 (player messages); TOTH = TICK minus those
 *     (inline code + the tail jmp 0x10CDA0); OTYP 0x90950 @0x8FBE6 (per-object type update dispatcher = movement physics +
 *     collision; inside OBJ; not in study builds: 63_tick_study owns that site); SND 0x28320 @0xBCB43 (gameplay sound update, first call of render_frame_windows: the no-game-time path also uses @0xBC8E5);
 *     NETG 0x9D980 @0xFAADF (network game update before the ticks), NETF 0x9EAE0 @0xBD867 (per-frame network); DIR 0x120160
 *     @0xBD90F (director), OBSV 0x11DD30 @0xBD92D (observer cameras). Labels: re/names.tsv (trust labels, evidence) - the
 *     provisional ones are named q_* there until reviewed.
 *   DERIVED (no hook: existing meters, read at the frame boundary):
 *     CULL  the culler's own CPU = gov_meter[0] (occ_last.cyc_r + cyc_t; 0 while OCCLUSION CULLING is OFF)
 *     IP    interpolation (gov_cyc_ip: ip_tick + ip_begin + ip_end)
 *     GOV   the governor itself (gov_frame core, net of waits; telem's own telemetry around it is DEV)
 *     LCLIP the light per-draw clip (gov_meter[1], inside REST: it runs in the LIT phase)
 *     REST  cpu_us - (TICK + FXF + SEAM + CULL + IP + GOV [+ SND NETG NETF DIR OBSV]) = Halo's render submission CPU, the main
 *           loop's other updates, our render-time hooks (light clip, SEAM records), the overlay is already out of cpu_us
 *     (TELEM) SREC the SEAM model record path (sem_rec_cycles; inside REST), DEV dev overhead (NOT in cpu_us)
 *   The SEAM split (gather / select / model path / contrast / housekeeping) is the hook's existing telem record (seam_cpu,
 *   seam_rbk: hw.py `seam status` cpu_us / rest); `hw.py frame attribution` shows it under seam.
 *
 * GPU IDLE BY CAUSE (every flavour, from the busy model's walk, gov.c gb_step; sample frames only = full markers): a gap where the
 * GPU had finished everything issued and waited for the CPU's next marker is STARVE (late kick: the CPU still building - and a
 * readback / timing wait of ours ends in such a gap: the worst marker id names the phase) before the limiter stamp, PACE after it
 * (Halo's limiter, lm_gmark); FLIP = frame - span (window begin -> Present) - the Present-side work = the
 * Present / flip wait + frame start. Not separable yet: readback stalls vs CPU building (both starve; gw = CPU wait on the GPU is
 * beside it), the mode-switch / capture waits (outside gameplay frames).
 *
 * Per frame: fa_last[] (us). Per governor window (GW_US, closed by gov.c with its own window): fa_mean[] / fa_max[] (us), fa_n
 * frames, fa_fr / fa_cpu / fa_gw means. Cost: release = 5 stubs + 2 shared thunks (~40 instructions per hooked call, TICK / AI /
 * OBJ / FXF once per tick or frame, SEAM once per frame), the frame close below; no allocation. */
extern u32 gov_tsc_us, gov_meter[], gov_cyc_ip, gov_busy_pp, gov_gpu_busy_last;   /* gov.c */
extern u32 gov_gi_starve, gov_gi_pace, gov_gi_span, gov_gi_wg, gov_gi_wk, gov_gi_seq;    /* gov.c gov_gpu_busy: this sample's idle split */
#ifdef TELEM
static u32 sem_rec_cycles;                           /* (seam_model.c: the frame's model record cycles; tentative definition, as seam_ctr.c) */
#endif
void seam_post(u32 W, u32 H, u32 gcal, u32 vis);
#define FA_STR_(x) #x
#define FA_STR(x)  FA_STR_(x)
#define FA_TICK  0
#define FA_AI    1
#define FA_OBJ   2
#define FA_FXF   3
#define FA_SEAM  4
#ifdef TELEM
#define FA_C87   5
#define FA_OFL   6
#define FA_TMR   7
#define FA_PLYB  8
#define FA_FXT   9
#define FA_PCTL  10
#define FA_FP    11
#define FA_ENG   12
#define FA_HS    13
#define FA_OLST  14
#define FA_PLYA  15
#define FA_HUD   16
#define FA_OTYP  17
#define FA_SND   18
#define FA_NETG  19
#define FA_NETF  20
#define FA_DIR   21
#define FA_OBSV  22
#define FA_NS    23                                  /* thunk sites */
#else
#define FA_NS    5
#endif
#define FA_CULL  (FA_NS + 0)
#define FA_IP    (FA_NS + 1)
#define FA_GOV   (FA_NS + 2)
#define FA_LCLIP (FA_NS + 3)
#define FA_REST  (FA_NS + 4)
#ifdef TELEM
#define FA_SREC  (FA_NS + 5)
#define FA_DEV   (FA_NS + 6)
#define FA_TOTH  (FA_NS + 7)
#define FA_N     (FA_NS + 8)
#else
#define FA_N     (FA_NS + 5)
#endif
#define FA_B(i)  (1u << (i))
#define FA_CO    __attribute__((noinline, optimize("Os")))   /* once per frame / window: size over speed (release tight) */
/* the top-level (disjoint) buckets: their sum + REST = cpu_us */
#ifdef TELEM
#define FA_TOP   (FA_B(FA_TICK) | FA_B(FA_FXF) | FA_B(FA_SEAM) | FA_B(FA_CULL) | FA_B(FA_IP) | FA_B(FA_GOV) | FA_B(FA_SND) | FA_B(FA_NETG) | \
                  FA_B(FA_NETF) | FA_B(FA_DIR) | FA_B(FA_OBSV))
#else
#define FA_TOP   (FA_B(FA_TICK) | FA_B(FA_FXF) | FA_B(FA_SEAM) | FA_B(FA_CULL) | FA_B(FA_IP) | FA_B(FA_GOV))
#endif
u32 fa_nbk = FA_N, fa_nsite = FA_NS;                 /* hw.py / tests: the layout of this flavour */
u32 fa_cyc[FA_NS];                                   /* thunks: cumulative net TSC per site (wraps; deltas per frame) */
u32 fa_t0[FA_NS], fa_w0[FA_NS], fa_ret[FA_NS], fa_tmp[3];
static u32 fa_zero;
u32 *fa_wait = &fa_zero;                             /* asm gov_step: &g_wait_all (until then nothing is subtracted) */
static u32 fa_prev[FA_NS];
u32 fa_last[FA_N];                                   /* last frame, us */
static u32 fa_ws[FA_N], fa_wm[FA_N], fa_wn, fa_wfr, fa_wcpu, fa_wgw;
u32 fa_mean[FA_N], fa_max[FA_N], fa_n, fa_fr, fa_cpu, fa_gw, fa_win;   /* the last closed window (fa_win: windows closed) */
u16 fa_jit[FA_N];
static u32 fa_jskip;                                 /* gov.c: the lever levels changed since the last window (no noise sample) */                                    /* EMA 1/8 of |window mean - the previous window's| per bucket (us): the
                                                      * measure's own noise for the governor's measured-gain judge (gov.c lr_start) */
static u32 fa_gcyc;                                  /* the governor's own net TSC since the last frame close */
/* GPU idle by cause (gov.c gov_gpu_busy writes gov_gi_* per sample frame; fa_frame sums them per window) */
#define FA_GI_STARVE 0
#define FA_GI_PACE   1
#define FA_GI_FLIP   2
static u32 fa_gseq, fa_gs[3], fa_gm[3], fa_gn, fa_gwk, fa_gwg;
u32 fa_gi_mean[3], fa_gi_max[3], fa_gi_n, fa_gi_wk, fa_gi_busy;   /* us per sample frame; worst starve marker (GM_*, 255 = the lm stamp); mean busy */
static u32 fa_gb;

/* the thunks (AT&T; see the header). fa_pre: [ret_pre][idx][caller ret][args] -> parks the caller's return address, books the start,
 * returns with [args] (no flag-changing instruction). fa_post: [idx] -> books the net cycles, returns to the caller (EFLAGS kept). */
#ifdef TELEM
#define FA_RPT "    call *slw_fn\n"                    /* slow-down region point before each stamp (helpers.h rt_tsc) */
#else
#define FA_RPT ""
#endif
__asm__(".text\n"
        "fa_pre:\n"
        "    movl %eax, fa_tmp\n    movl %ecx, fa_tmp+4\n    movl %edx, fa_tmp+8\n"
        "    movl 4(%esp), %ecx\n    movl 8(%esp), %eax\n    movl %eax, fa_ret(,%ecx,4)\n"
        "    movl (%esp), %eax\n    movl %eax, 8(%esp)\n"
        FA_RPT
        "    movl fa_wait, %eax\n    movl (%eax), %eax\n    movl %eax, fa_w0(,%ecx,4)\n"
        "    rdtsc\n    movl %eax, fa_t0(,%ecx,4)\n"
        "    movl fa_tmp, %eax\n    movl fa_tmp+4, %ecx\n    movl fa_tmp+8, %edx\n"
        "    leal 8(%esp), %esp\n    ret\n"
        "fa_post:\n"
        "    pushfl\n"
        "    movl %eax, fa_tmp\n    movl %ecx, fa_tmp+4\n    movl %edx, fa_tmp+8\n"
        "    movl 4(%esp), %ecx\n"
        FA_RPT
        "    rdtsc\n    subl fa_t0(,%ecx,4), %eax\n"
        "    movl fa_wait, %edx\n    movl (%edx), %edx\n    subl fa_w0(,%ecx,4), %edx\n"
        "    subl %edx, %eax\n    jae 1f\n    xorl %eax, %eax\n"
        "1:  addl %eax, fa_cyc(,%ecx,4)\n"
        "    movl fa_ret(,%ecx,4), %eax\n    movl %eax, 4(%esp)\n"
        "    movl fa_tmp, %eax\n    movl fa_tmp+4, %ecx\n    movl fa_tmp+8, %edx\n"
        "    popfl\n    ret\n");
#define FA_SITE(name, idx, target) \
    __asm__(".text\n.globl " #name "\n" #name ":\n    pushl $" FA_STR(idx) "\n    call fa_pre\n    call " #target "\n    pushl $" FA_STR(idx) "\n    jmp fa_post\n")
#ifdef TELEM
/* stop AFTER the stock tick, before its caller increments both time
 * counters and decrements ESI. Keep ip_tick_wrap's attribution tail unchanged.
 * The disarmed path preserves the stock tick's complete return context. */
u32 b42_stop_tick;                                  /* absolute NEXT frozen tick; 0 disarms */
__asm__(".text\n"
        "b42_tick:\n    call 0x109760\n"
        "    pushfl\n    pushl %eax\n    pushl %ecx\n"
        "    movl b42_stop_tick, %ecx\n    testl %ecx, %ecx\n    jz 1f\n"
        "    movl 0x2F8CA0, %eax\n    decl %ecx\n    cmpl %ecx, 0xC(%eax)\n    jb 1f\n"
        "    movl $0, 0x18(%eax)\n    movl $0, 0x1C(%eax)\n    movl $1, %esi\n"
        "1:  popl %ecx\n    popl %eax\n    popfl\n    ret\n");
FA_SITE(fa_s_tick, FA_TICK, b42_tick);
#else
FA_SITE(fa_s_tick, FA_TICK, 0x109760);               /* ip_tick_wrap: jmp (the caller's return address is on the stack) */
#endif
FA_SITE(fa_s_ai,   FA_AI,   0x14A162);
FA_SITE(fa_s_obj,  FA_OBJ,  0x900E0);
FA_SITE(fa_s_fxf,  FA_FXF,  0x108FD0);
FA_SITE(fa_s_seam, FA_SEAM, seam_post);
#ifdef TELEM
FA_SITE(fa_s_c87,  FA_C87,  0x1AD88);
FA_SITE(fa_s_ofl,  FA_OFL,  0x108A10);
FA_SITE(fa_s_tmr,  FA_TMR,  0x108810);
FA_SITE(fa_s_plyb, FA_PLYB, 0xF73F0);
FA_SITE(fa_s_fxt,  FA_FXT,  0x1138B0);
FA_SITE(fa_s_pctl, FA_PCTL, 0xF7C40);
FA_SITE(fa_s_fp,   FA_FP,   0xD8BC0);
FA_SITE(fa_s_eng,  FA_ENG,  0x107CB0);
FA_SITE(fa_s_hs,   FA_HS,   0xE7140);
FA_SITE(fa_s_olst, FA_OLST, 0x119460);
FA_SITE(fa_s_plya, FA_PLYA, 0xF5BF0);
FA_SITE(fa_s_hud,  FA_HUD,  0xE2A00);
FA_SITE(fa_s_otyp, FA_OTYP, 0x90950);
FA_SITE(fa_s_snd,  FA_SND,  0x28320);
FA_SITE(fa_s_netg, FA_NETG, 0x9D980);
FA_SITE(fa_s_netf, FA_NETF, 0x9EAE0);
FA_SITE(fa_s_dir,  FA_DIR,  0x120160);
FA_SITE(fa_s_obsv, FA_OBSV, 0x11DD30);
#endif

/* the governor's own cost: a scope in gov_frame_core (cleanup: every return), net of the waits inside (telem: the recorder) */
struct fa_sc { u32 t, w; };
static __attribute__((noinline)) void fa_gov_end(struct fa_sc *s)
{
    u32 dt = rt_tsc() - s->t, w = *fa_wait - s->w;     /* (the region point books its own cost as a wait first) */
    fa_gcyc += dt > w ? dt - w : 0u;
}
#ifdef TELEM
static inline __attribute__((always_inline)) struct fa_sc fa_gov_begin(void) { struct fa_sc s; s.t = rt_tsc(); s.w = *fa_wait; return s; }
#define FA_GOV_SCOPE() struct fa_sc fa_gs_ __attribute__((cleanup(fa_gov_end))) = fa_gov_begin()
#else
#define FA_GOV_SCOPE() struct fa_sc fa_gs_ __attribute__((cleanup(fa_gov_end))) = { rdtsc32(), *fa_wait }
#endif

FA_CO static void fa_clear(void)
{
    u32 i;
    for (i = 0; i < FA_N; i++) fa_ws[i] = fa_wm[i] = 0;
    fa_wn = fa_wfr = fa_wcpu = fa_wgw = 0;
    for (i = 0; i < 3u; i++) fa_gs[i] = fa_gm[i] = 0;
    fa_gn = fa_gwg = fa_gb = 0; fa_gwk = 0xFFu;
}
/* the frame close (gov_frame_core, first thing; frame_us / cpu_us / gw_us as the governor gets them) */
FA_CO static void fa_frame(u32 frame_us, u32 cpu_us, u32 gw_us, u32 active)
{
    u32 i, k = gov_tsc_us ? gov_tsc_us : 733u, top = 0;
    for (i = 0; i < FA_NS; i++) { u32 c = fa_cyc[i]; fa_last[i] = (c - fa_prev[i]) / k; fa_prev[i] = c; }
    fa_last[FA_CULL] = gov_meter[0];
    fa_last[FA_LCLIP] = gov_meter[1];
    fa_last[FA_IP] = gov_cyc_ip / k;                  /* (read before the core moves it into its window) */
    fa_last[FA_GOV] = fa_gcyc / k; fa_gcyc = 0;
#ifdef TELEM
    fa_last[FA_SREC] = sem_rec_cycles / k;
    fa_last[FA_DEV] = dev_overhead_us;               /* (dev_frame ran in gov_tick: this frame's) */
    {
        u32 s = fa_last[FA_AI] + fa_last[FA_OBJ];       /* (the tick's own sites: AI, OBJ and C87 .. HUD) */
        for (i = FA_C87; i <= FA_HUD; i++) s += fa_last[i];
        fa_last[FA_TOTH] = fa_last[FA_TICK] > s ? fa_last[FA_TICK] - s : 0u;
    }
#endif
    for (i = 0; i < FA_REST; i++) if (FA_TOP & FA_B(i)) top += fa_last[i];
    fa_last[FA_REST] = cpu_us > top ? cpu_us - top : 0u;
    if (gov_gi_seq != fa_gseq) {                      /* a new busy-model sample (frame-2): its idle split */
        u32 v[3], sp = gov_gi_span + gov_busy_pp;
        fa_gseq = gov_gi_seq;
        v[FA_GI_STARVE] = gov_gi_starve; v[FA_GI_PACE] = gov_gi_pace; v[FA_GI_FLIP] = frame_us > sp ? frame_us - sp : 0u;
        if (active && frame_us <= 250000u && gov_gpu_busy_last > 1u) {
            for (i = 0; i < 3u; i++) { fa_gs[i] += v[i]; if (v[i] > fa_gm[i]) fa_gm[i] = v[i]; }
            if (gov_gi_wg > fa_gwg) { fa_gwg = gov_gi_wg; fa_gwk = gov_gi_wk; }
            fa_gb += gov_gpu_busy_last; fa_gn++;
        }
    }
    if (!active || frame_us > 250000u || !cpu_us) { fa_clear(); return; }
    for (i = 0; i < FA_N; i++) { fa_ws[i] += fa_last[i]; if (fa_last[i] > fa_wm[i]) fa_wm[i] = fa_last[i]; }
    fa_wn++; fa_wfr += frame_us; fa_wcpu += cpu_us; fa_wgw += gw_us;
}
/* the governor's window closed (gov_frame_core): publish its means / maxima */
FA_CO static void fa_window(void)
{
    u32 i, n = fa_wn;
    if (!n) return;
    for (i = 0; i < FA_N; i++) {
        u32 m = fa_ws[i] / n, d = m > fa_mean[i] ? m - fa_mean[i] : fa_mean[i] - m;
        if (fa_win && !fa_jskip) fa_jit[i] = (u16)((s32)fa_jit[i] + ((s32)(d < 65535u ? d : 65535u) - (s32)fa_jit[i]) / 8);   /* window-to-window noise */
        fa_mean[i] = m; fa_max[i] = fa_wm[i];
    }
    fa_n = n; fa_fr = fa_wfr / n; fa_cpu = fa_wcpu / n; fa_gw = fa_wgw / n;
    fa_gi_n = fa_gn;
    for (i = 0; i < 3u; i++) { fa_gi_mean[i] = fa_gn ? fa_gs[i] / fa_gn : 0u; fa_gi_max[i] = fa_gm[i]; }
    fa_gi_wk = fa_gwk; fa_gi_busy = fa_gn ? fa_gb / fa_gn : 0u;
    fa_win++;
    fa_clear();
}

#if defined(TELEM) || defined(PLAYTEST)
/* dev flavours: the FULL stats ATTR line (61_stats stats_gpu_lines, after the LIT / BSPN / FX detail lines): window means in ms, 0.1 ms; EDI-style wide text.
 * Returns the end (the asm terminates the line). Release has no line (not a governor input; release stays tight). */
static u16 *fa_put(u16 *d, const char *s) { while (*s) *d++ = (u16)(u8)*s++; return d; }
static u16 *fa_ms(u16 *d, u32 us)
{
    u32 t = (us + 50u) / 100u, q = t / 10u;
    char b[12]; int n = 0;
    do { b[n++] = (char)('0' + q % 10u); q /= 10u; } while (q && n < 10);
    while (n) *d++ = (u16)b[--n];
    *d++ = '.'; *d++ = (u16)('0' + t % 10u);
    return d;
}
__attribute__((used)) u16 *fa_stats_line(u16 *d)
{
    static const char *const nm[] = { "TICK ", " AI ", " OBJ ", " FX ", " GEAA " };
    u32 i;
    d = fa_put(d, "ATTR ");
    for (i = 0; i < 5u; i++) { d = fa_put(d, nm[i]); d = fa_ms(d, fa_mean[i]); }
    d = fa_put(d, " CULL "); d = fa_ms(d, fa_mean[FA_CULL]);
    d = fa_put(d, " INTERP "); d = fa_ms(d, fa_mean[FA_IP]);
    d = fa_put(d, " GOV "); d = fa_ms(d, fa_mean[FA_GOV]);
    d = fa_put(d, " REST "); d = fa_ms(d, fa_mean[FA_REST]);
    d = fa_put(d, " OF "); d = fa_ms(d, fa_cpu);
    d = fa_put(d, "  GPU IDLE STARVE "); d = fa_ms(d, fa_gi_mean[FA_GI_STARVE]);
    d = fa_put(d, " PACE "); d = fa_ms(d, fa_gi_mean[FA_GI_PACE]);
    d = fa_put(d, " FLIP "); d = fa_ms(d, fa_gi_mean[FA_GI_FLIP]);
    return d;
}
#endif
