/* dyn_res.c - DYNAMIC RESOLUTION (was src/asm/33_dyn_res.asm, #55 ASM -> C;
 * #included by occ.c after gpu_timing.c). The asm file keeps only the thin
 * register-preserving entry stubs (dyn_request / dyn_set_level / dyn_tick /
 * dyn_test_shot / clear_front_buffers / tsc_calibrate / dyn_clock), the equ
 * aliases for the state below, and the bridge table. What moved here is all
 * of the logic those stubs ran: the per-map request, the level apply
 * (res_compute + res_halo_apply without a D3D reset), the quarter-texture
 * resize, the dyn_test sweep, the 8-frame window controller, and the
 * front-buffer clear.
 *
 * Every entry is integer-only (general-regs-only, Os, noinline): the stubs
 * call them without occ_xsave, so no SSE / MMX / x87 may appear. The one
 * x87 site the asm had (H * sqrt(0.86 B / GPU) in the slow-window cut) is
 * exact integer arithmetic below, reproducing the fild / fsqrt / fistp
 * result including round-to-nearest-even. The TSC is read only through
 * pf_now() / pf_to_us() (src/pf.h, the only C home of rdtsc); there is no
 * raw rdtsc in this file, so 33_dyn_res.asm leaves meter_exceptions.tsv.
 *
 * Asm-owned cells and entry points reach C through the bridge table the
 * stub file defines (struct dyn_bridge: res_mode_dyn / g_halo_noq /
 * g_cur_dynH / g_res_W / g_res_H / g_res_tmp by pointer, res_compute /
 * res_halo_apply / take_screenshot as function pointers; res_compute's
 * EAX = mode contract goes through the dyn_res_compute_tramp stub).
 * C-owned cells keep their asm names through the equ aliases in
 * 33_dyn_res.asm (g_dyn_H / g_dyn_maxH / g_dyn_minH / g_dyn_changes /
 * g_dyn_test / g_dyn_tcount / g_dyn_tseq are read by 32 / 42 / 60 / 61).
 * The two asm-owned scalars dyn_tick reads once (g_dyn_force in
 * 42_gov_glue_ab.asm, g_gov_en beside it) are snapshot arguments. */
#define DYN_GR __attribute__((target("general-regs-only"), noinline, optimize("Os")))

#define DYN_MODE        6u                /* DYN_MODE (00_header.asm): DYNAMIC RESOLUTION row of res_modes */
#define DYN_STEP        36                /* one level step, in render-height lines */
#define DYN_UP_BASE     2u                /* windows (8 frames) at target before a probe up */
#define DYN_TEST_FRAMES 4u                /* frames between dyn_test sweep shots */

extern u8 set_dyn, set_dyn_max, set_dyn_min, set_fps, set_vsync; /* ui_opts.c: effective per-map settings */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c: mode in force, pending request (-1 = none) */
extern u32 g_loading_override;            /* gpu_res.c: loading screen forced plain 720P */
extern u32 g_hy_active;                   /* gpu_hybrid.c: the UI state is on this frame */
extern u32 g_resolve_push;                /* gpu_resolve.c: D3D push pointer after the last resolve */
extern u32 gov_policy;                    /* gov.c: 1 / 2 = the governor drives the size, dyn_tick stands down */
extern u32 gov_gpu_lim;                   /* gov.c: last window was GPU-limited (the cut evidence) */
extern u32 gov_gpu_med;                   /* gov.c: smoothed GPU estimate at this size (us) */
extern u32 gov_res_cut_ok;                /* gov.c: cut gate (zeroed here on every size change) */
void pf_cal_tick(void);                   /* pf.c: the 1 s TSC-rate fallback (asm tsc_calibrate) */

/* the bridge to the asm-owned state (table in 33_dyn_res.asm, this order) */
struct dyn_bridge {
    u32 *mode_dyn;                        /* res_mode_dyn (30_res_modes.asm): [5] = W, [6] = H */
    u8 *halo_noq;                         /* g_halo_noq (32_res_switch.asm): skip the quarter re-create */
    u32 *cur_dynH;                        /* g_cur_dynH (32_res_switch.asm): the height the Halo side has */
    u32 *res_W, *res_H;                   /* g_res_W / g_res_H (30_res_modes.asm): logical size in force */
    u32 *res_tmp;                         /* g_res_tmp (30_res_modes.asm): scratch, kept written as the asm did */
    void (*res_compute)(u32 mode);        /* 30_res_modes.asm via dyn_res_compute_tramp (EAX = mode) */
    void (*res_halo_apply)(void);         /* 32_res_switch.asm (pushad) */
    void (*take_screenshot)(void);        /* 60_debug_tools.asm (pushad) */
};

/* the dynamic-resolution state (was the data tail of 33_dyn_res.asm) */
static const u16 dyn_max_tab[5] = { 720, 648, 576, 540, 468 };          /* all H = 36k -> W = 64k, exact 16:9 */
static const u16 dyn_min_tab[9] = { 360, 432, 468, 540, 576, 720, 324, 288, 252 }; /* governor lower minimums appended (ini indices kept) */
u32 g_dyn_H;                              /* render height in use (0 = dynamic resolution off) */
u32 g_dyn_maxH = 720;
u32 g_dyn_minH = 360;
u32 g_dyn_sum, g_dyn_n;                   /* the open 8-frame window: sum (us), frames in it */
u32 g_dyn_good;                           /* consecutive at-target windows */
u32 g_dyn_probe;                          /* windows left in which a slow window fails the probe */
u32 g_dyn_up_wait = DYN_UP_BASE;          /* at-target windows before a probe up (doubles on a failed probe) */
u32 g_dyn_changes;                        /* level changes so far (overlay DYN) */
u8 g_dyn_valid;                           /* g_dyn_tsc holds a live stamp */
u32 g_dyn_tsc;                            /* last frame's TSC stamp (low) */
u32 g_dyn_ema;                            /* trimmed window average at the last cut (debug view) */
u32 g_dyn_skip;                           /* skip judging the first window after a level change */
u32 g_dyn_gdiv = 1;                       /* GPU us the step-down size was computed from */
u32 g_dyn_win[8] __attribute__((aligned(4))); /* the window's frame times (us) */
u32 g_dyn_fps = 30;                       /* governor target frame rate (30 / 60) */
u32 g_dyn_test;                           /* ini dyn_test: sweep shots instead of controlling */
u32 g_dyn_tcount;                         /* frames until the next sweep shot */
u32 g_dyn_tseq;                           /* sweep state: 1 = stepping down, 2 = back at max, 0 = done */

/* res_mode_dyn W/H from g_dyn_H (W = H*16/9 rounded to even) */
static DYN_GR void dyn_write_mode(const struct dyn_bridge *b)
{
    b->mode_dyn[6] = g_dyn_H;
    b->mode_dyn[5] = (((g_dyn_H << 4) / 9u) + 1u) & ~1u;
}

/* quarter_resize: the quarter texture (0x2E35AC) and its level-0 surface
 * (0x2E35B4) Size -> (H/2-1)<<12 | (W/2-1), pitch bits kept. The texture is
 * LINEAR, created at MAX/2 by the mode switch; only its Size changes, so it
 * samples exactly like a fresh W/2 x H/2 texture. */
static DYN_GR void dyn_quarter_resize(const struct dyn_bridge *b)
{
    u32 size = (((*b->res_H >> 1) - 1u) << 12) | ((*b->res_W >> 1) - 1u);
    u32 i;
    for (i = 0; i < 2u; i++) {
        u32 tex = *(volatile const u32 *)(0x2E35ACu + i * 8u);
        u32 old;
        if (!tex) continue;
        old = *(volatile const u32 *)(tex + 0x10u);
        if (!old) continue;               /* swizzled (no Size): leave */
        *(volatile u32 *)(tex + 0x10u) = (old & 0xFF000000u) | size;
    }
}

/* EAX = new H -> apply without a D3D reset (frame buffers, temp and resolve
 * surfaces and the quarter texture stay at MAX size; all per-size constants
 * follow). No GPU idle wait / texture re-create per step: each used to stall
 * the pipeline and re-allocate contiguous memory, causing more drops. */
static DYN_GR void dyn_apply(s32 h, const struct dyn_bridge *b)
{
    if (h < (s32)g_dyn_minH) h = (s32)g_dyn_minH;
    if (h > (s32)g_dyn_maxH) h = (s32)g_dyn_maxH;
    if ((u32)h == g_dyn_H) return;
    g_dyn_H = (u32)h;
    dyn_write_mode(b);
    b->res_compute(DYN_MODE);
    *b->halo_noq = 1u;
    b->res_halo_apply();
    *b->halo_noq = 0u;
    *b->cur_dynH = g_dyn_H;               /* what the Halo side has (res_switch compares) */
    dyn_quarter_resize(b);
    g_resolve_push = 0;
    g_dyn_changes++;
    g_dyn_skip = 1;
}

DYN_GR void dyn_set_level_c(s32 h, const struct dyn_bridge *b)
{
    dyn_apply(h, b);
}

/* called inside res_request_for_map (after ui_map_pick): EBX = mode in/out.
 * The map type's DYNAMIC RES setting overrides the requested mode. */
DYN_GR u32 dyn_request_c(u32 mode, const struct dyn_bridge *b)
{
    u32 maxH, minH;
    if (!set_dyn) {
        g_dyn_H = 0;
        return mode;
    }
    set_vsync = 0;                        /* frame timing needs vblank pacing */
    g_dyn_fps = set_fps ? 60u : 30u;      /* governor target = the mode's FRAME RATE */
    maxH = dyn_max_tab[set_dyn_max < 5u ? set_dyn_max : 0u];
    minH = dyn_min_tab[set_dyn_min < 9u ? set_dyn_min : 0u];
    if (minH > maxH) minH = maxH;         /* min > max: fixed at max */
    g_dyn_maxH = maxH;
    g_dyn_minH = minH;
    g_dyn_H = maxH;                       /* start at MAX (buffers sized for it) */
    dyn_write_mode(b);
    g_dyn_valid = 0;
    g_dyn_up_wait = DYN_UP_BASE;
    return DYN_MODE;
}

/* dyn_test sweep: shot at MAX, every level down to MIN, MAX again */
DYN_GR void dyn_test_shot_c(const struct dyn_bridge *b)
{
    dyn_apply((s32)g_dyn_maxH, b);
    g_dyn_tseq = 1;
    g_dyn_tcount = DYN_TEST_FRAMES;
}

static DYN_GR void dyn_test_step(const struct dyn_bridge *b)
{
    b->take_screenshot();
    if (g_dyn_tseq == 2u) {
        g_dyn_tseq = 0;
        return;
    }
    if ((s32)g_dyn_H > (s32)g_dyn_minH) {
        dyn_apply((s32)g_dyn_H - DYN_STEP, b);
    } else {
        g_dyn_tseq = 2;
        dyn_apply((s32)g_dyn_maxH, b);
    }
    g_dyn_tcount = DYN_TEST_FRAMES;
}

/* round(H * sqrt(t / g)) exactly as the asm's fild / fidiv / fsqrt / fmulp /
 * fistp did (round to nearest, ties to even), in integer arithmetic only.
 * H <= 720 and t <= 28666 (0.86 * 1e6/30), so every product fits u64 and no
 * 64-bit division is needed: binary-search n = floor(H * sqrt(t / g)) over
 * [0, H] (a value above H clamps to the one-step cut either way), then
 * compare 4 H^2 t against g (2n+1)^2 for the rounding. */
static DYN_GR u32 dyn_sqrt_round(u32 h, u32 t, u32 g)
{
    u64 lhs = (u64)h * h * t;             /* (H * sqrt(t/g))^2 * g */
    u32 lo = 0, hi = h;
    u64 mid2;
    while (lo < hi) {
        u32 mid = (lo + hi + 1u) >> 1;
        if ((u64)mid * mid * g <= lhs) lo = mid;
        else hi = mid - 1u;
    }
    mid2 = (u64)(2u * lo + 1u) * (2u * lo + 1u) * g;
    if (4u * lhs > mid2) return lo + 1u;
    if (4u * lhs == mid2) return lo + (lo & 1u);   /* exact .5: fistp rounds to even */
    return lo;
}

/* the controller, once per frame from present_hook: from the measured frame
 * time pick the next render height (DYN_STEP granularity) within the
 * min/max of the menu setting; idle while loading / switching. */
DYN_GR void dyn_tick_c(const struct dyn_bridge *b, u32 dyn_force, u32 gov_en)
{
    u32 now, us, avg, budget, i, largest, second;
    if (g_res_cur != DYN_MODE || g_res_pending != 0xFFFFFFFFu || g_loading_override) {
        g_dyn_valid = 0;
        g_dyn_ema = 0;
        goto clear;
    }
    if (g_hy_active) return;
    /* ini dyn_test=1: controller off; the screenshot press shoots the
     * current level, flips max<->min, and shoots again DYN_TEST_FRAMES later */
    if (g_dyn_test) {
        if (!g_dyn_tcount) return;
        if (--g_dyn_tcount) return;
        dyn_test_step(b);
        return;
    }
    if (dyn_force) goto clear;            /* governor forced height: no controller */
    if (gov_en && (gov_policy == 1u || gov_policy == 2u)) goto clear; /* the governor drives the size */
    /* Evaluate windows rather than a per-frame EMA: a single missed vblank
     * under vsync must not drive repeated drops to the minimum resolution.
     * 8-frame windows of frame time (us), mean of the 6 fastest;
     * r = avg / B (B = 1e6/TARGET)
     * r > 1.10 -> H *= sqrt(0.86/r) (nearest 36-line step, at least one);
     *   a single 50 ms frame in 8 (r 1.06) does not count
     * r <= 1.03 for up_wait windows -> +1 step; a slow window within
     *   2 windows after = failed probe -> up_wait x2, a survived probe resets it
     * frames > 250 ms (load / pause) restart the window */
    now = pf_now();
    us = now - g_dyn_tsc;
    g_dyn_tsc = now;
    if (!g_dyn_valid) {
        g_dyn_valid = 1;
        goto clear;
    }
    pf_cal_tick();                        /* cycles per us measured (upgrades / overclocks need the measured rate) */
    us = pf_to_us(us);
    if (us > 250000u) goto clear;
    g_dyn_win[g_dyn_n] = us;
    g_dyn_sum += us;
    if (++g_dyn_n < 8u) return;
    if (g_dyn_skip) {                     /* first window after a level change: a switch can cost a */
        g_dyn_skip = 0;                   /* frame or two (Halo re-sizes per-window state), never judge it */
        goto clear;
    }
    /* trimmed mean = (sum - 2 largest) / 6: one or two spikes per window
     * (CPU hitches, streaming: resolution can't fix those) don't count */
    largest = 0;
    second = 0;
    for (i = 0; i < 8u; i++) {
        u32 v = g_dyn_win[i];
        if (v > largest) { second = largest; largest = v; }
        else if (v > second) second = v;
    }
    avg = (g_dyn_sum - largest - second) / 6u;
    budget = 1000000u / g_dyn_fps;        /* B */
    if (avg * 100u > budget * 110u) {     /* slow window */
        g_dyn_good = 0;
        /* a slow window moves the size only when the GPU is what holds the
         * frame back (gov.c gov_gpu_evidence, last governor window: the CPU
         * waited on the GPU, or late with no limiter / vblank slack). Under
         * vsync a frame is quantised (33.3 when 16.7 is missed): at FRAME
         * RATE 60 any CPU-caused miss read r = 2 here and the size stepped
         * to the minimum and never came back. */
        if (!gov_gpu_lim) goto clear;
        if (g_dyn_probe) {                /* a probe just failed: wait longer, and just undo it */
            u32 wait;
            g_dyn_probe = 0;              /* (vsync turns a small overload into a 50 ms frame: */
            wait = g_dyn_up_wait * 2u;    /* r says 1.5 when it is barely over) */
            g_dyn_up_wait = wait <= 16u ? wait : 16u;
            dyn_apply((s32)g_dyn_H - DYN_STEP, b);
            gov_res_cut_ok = 0;           /* estimate is for the old size until GR_CONF windows at this one */
            goto clear;
        }
        if (!gov_res_cut_ok) goto clear;  /* a cut also needs GR_CONF governor windows at this size (else
                                           * gov_gpu_med is still the pre-cut estimate: a 3-step cut repeated ~1.5 s) */
        /* newH = H * sqrt(0.86 B / GPU) on the governor's smoothed GPU
         * estimate (gov_gpu_med), not the vsync-quantised frame time;
         * nearest step, at least one, at most 3 (gov.c GR_MAXSTEP) */
        g_dyn_ema = avg;                  /* kept for the debug view */
        g_dyn_gdiv = gov_gpu_med ? gov_gpu_med : budget; /* no estimate: one step */
        *b->res_tmp = (budget * 86u) / 100u;
        i = dyn_sqrt_round(g_dyn_H, *b->res_tmp, g_dyn_gdiv);
        *b->res_tmp = i;
        i = ((i + DYN_STEP / 2) / DYN_STEP) * DYN_STEP;
        if ((s32)i > (s32)g_dyn_H - DYN_STEP) i = g_dyn_H - DYN_STEP;         /* at least one step */
        if ((s32)i < (s32)g_dyn_H - 3 * DYN_STEP) i = g_dyn_H - 3 * DYN_STEP; /* at most 3 steps per window */
        dyn_apply((s32)i, b);
        gov_res_cut_ok = 0;
        goto clear;
    }
    if (g_dyn_probe && --g_dyn_probe == 0u)
        g_dyn_up_wait = DYN_UP_BASE;      /* probe survived: base wait again */
    if (avg * 100u > budget * 103u) goto clear;   /* not at target */
    if (++g_dyn_good < g_dyn_up_wait) goto clear;
    g_dyn_good = 0;
    if ((s32)g_dyn_H >= (s32)g_dyn_maxH) goto clear;
    dyn_apply((s32)g_dyn_H + DYN_STEP, b);
    gov_res_cut_ok = 0;                   /* estimate is for the old size until GR_CONF windows at this one */
    g_dyn_probe = 2;                      /* a slow window within 2 = failed probe */
clear:
    g_dyn_sum = 0;
    g_dyn_n = 0;
}

/* dyn_clock: EAX = TSC low (own label: emu stub) */
DYN_GR u32 dyn_clock_c(void)
{
    return pf_now();
}

/* clear_front_buffers: new frame buffers come from the pool and hold
 * whatever the previous mode left there; the loading screen (front-buffer
 * feedback) and the screen effects would pick that garbage up. Zero every
 * 1x surface after the back buffer (dev+0x2168, +0x2180, +0x2198 stops at
 * the depth block; AA mode keeps its fronts there too), by their real size
 * (pitch*rows from Size): at 1080 the pitch is 10240 (2560 px), and clearing
 * W*H dwords left a quarter of each surface holding old pool contents
 * (garbage lines flashing between buffers with TB at 1080I). */
DYN_GR void dyn_clear_front_c(void)
{
    u32 s;
    for (s = 0; s < 3u; s++) {
        const volatile u32 *surf = (const volatile u32 *)(0x18F800u + 0x2150u + s * 0x18u); /* D3D_DEV + flip chain */
        u32 data = surf[1];               /* Data (physical) */
        u32 size, count, i;
        volatile u32 *p;
        if (!data || data >= 0x08000000u) continue;
        size = surf[4];                   /* Size: pitch/64-1 <<24 | H-1 <<12 | W-1 */
        if (!size) continue;
        count = ((((size >> 24) + 1u) << 4) * (((size >> 12) & 0xFFFu) + 1u)); /* pitch dwords * rows */
        p = (volatile u32 *)(data | 0x80000000u);
        for (i = 0; i < count; i++) p[i] = 0;
    }
}
