/* present_pacing.c - present pacing and the Present-time frame logic (frame module; #included by occ.c after tick.c).
 * Ported from src/asm/31_present_pacing.asm (#55). The asm file keeps the hook entry points the patch table names
 * (createdevice_hook / present_hook / vbl_hook / ip_tick_wrap / ip_render_wrap), the exact call order around
 * D3D_PRESENT, the stdcall stack dances, occ_xsave / occ_xrest around the SSE interpolation bodies, and the
 * CR0.WP code patch of the AA flip argument; every decision, stamp and state update behind those stubs is here.
 * C owns the storage the asm file used to define (g_pw_wait, g_vbl_*, g_late_up, g_ip_low, g_pffix); the asm keeps
 * `equ` aliases for the names sibling asm files read (47 waits, 60 debug tools, 62 telem: the #370 pattern).
 * Integer-only (no SSE / MMX) except the three interpolation meter wrappers at the top, which the stubs
 * already bracket with occ_xsave; the TSC is read only through pf_now() / rt_tsc()
 * (src/pf.h), which is what lets the meter exception line for 31_present_pacing.asm go. Asm-owned cells are passed
 * by pointer or value (g_ir, g_pp, g_boot_pp, g_cur_physH, g_ovl_fr, g_wait_run, g_tl_late, the IP_EN_SRC byte:
 * a rating build points that define at a different byte, so the stub reads it, not this file). */
extern u32 gov_cyc_ip;                    /* gov.c: TSC of the interpolation work since the last frame */
extern u32 g_res_cur;                     /* gpu_res.c */
extern u8  set_fps;                       /* ui_opts.c */
void ip_tick(void);                       /* interp.c */
void ip_begin(void);
void ip_end(void);

static inline u32 pp_ip_active(u32 ip_en)
{
    return ip2_want_active(ip_en, (u32)*(volatile const u16 *)STK_MAP_TYPE,
                           (u32)(set_fps == 0u && g_res_cur != 7u));
}

/* Interpolation wraps (interp.c): the option byte and the governor meter. ip_en is the IP_EN_SRC byte the stub
 * read (g_ip_en, or the rating build's byte). The meter is the region clock (rt_tsc: TELEM slow-down point),
 * booked to gov_cyc_ip exactly as the asm bracket did. These three wrappers are the one part of this file
 * outside the no-SSE target: ip_tick / ip_begin / ip_end are SSE bodies and must not inline into a no-SSE
 * caller (the compiler rejects their inner SSE-convention calls), and the stubs already bracket every call
 * here with occ_xsave / occ_xrest, so xmm is protected exactly as it was around the asm bracket. The wrapper
 * bodies themselves are integer-only. */
void pp_ip_tick_c(u32 ip_en)
{
    u32 t;
    ip_on = pp_ip_active(ip_en);
    t = rt_tsc();
    ip_tick();
    gov_cyc_ip += rt_tsc() - t;
}
void pp_ip_begin_c(void)
{
    u32 t = rt_tsc();
    ip_begin();
    gov_cyc_ip += rt_tsc() - t;
}
void pp_ip_end_c(void)
{
    u32 t = rt_tsc();
    ip_end();
    gov_cyc_ip += rt_tsc() - t;
}

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define PP_STD __attribute__((stdcall))

/* C-owned state (was the data tail of 31_present_pacing.asm) */
u32 g_pw_wait;                            /* limiter / vblank waits (telemetry/dev accounting; reset by vsync_apply) */
u32 g_vbl_tsc, g_vbl_per, g_vbl_lim;      /* last vblank TSC, refresh period, SOFT tear window (vbl_hook) */
u32 g_late_up;                            /* late_upscale stretched this Present; restore IR after it */
u8  g_ip_low = 1;                         /* constant-lag interpolation (always on) */
u8  g_pffix = 1;                          /* per-frame nodes follow the blended root */
u32 pp_flip_arg;                          /* the AA/copy flip argument vsync_apply chose (0x300 immediate / 0x304 on vblank); the stub patches it into stock code */
u8  ip_alloc_failed;                      /* an interpolation pool allocation failed once: never retry */

/* defined by later includes of this TU */
extern u32 g_res_cur, g_res_pending;      /* gpu_res.c */
extern u8  g_loading_seen;                /* gpu_res.c: the loading screen drew this frame */
extern u32 g_hy_active;                   /* gpu_hybrid.c: the hybrid UI state is on this frame */
extern u32 g_resolve_push;                /* gpu_resolve.c */
extern u32 g_resolve_frame_n, g_resolve_last_n;
extern u8  set_vsync, set_fps, set_pstats;/* ui_opts.c (effective values) */
extern u8  pf_ov_lv;                      /* pf_ov.c: the live stats level (asm st_lv) */

/* CreateDevice hook: capture Halo's present parameters (16 dwords) before the stock call. */
void pp_createdevice_c(const u32 *pp, u32 *boot_pp)
{
    struct pp_block { u32 w[16]; };
    *(struct pp_block *)boot_pp = *(const struct pp_block *)pp;
}

/* The overlay CPU bracket of present_hook: net draw time (TSC minus the GPU waits inside it, clamped at zero)
 * booked to OVL_CPU and published as this frame's overlay CPU (the governors exclude it). g_wait_run is
 * 49_gpu_markers.asm's accumulator, g_ovl_fr is 30_res_modes.asm's cell; both arrive by pointer. */
static u32 pp_ovl_t0, pp_ovl_w0;
void pp_ovl_begin_c(const u32 *wait_run)
{
    pp_ovl_t0 = pf_now();
    pp_ovl_w0 = *wait_run;
}
void pp_ovl_end_c(const u32 *wait_run, u32 *ovl_fr)
{
    u32 dt = pf_now() - pp_ovl_t0, w = *wait_run - pp_ovl_w0;
    if (w > dt) w = dt;
    dt -= w;
    PF_ADD(OVL_CPU, dt);
    *ovl_fr = dt;
}

/* The debug overlay at Present, after cinematic letterbox 0x5D340. 4:3 modes: 640x480 UI bounds; HD modes:
 * 854x480 layout on the full 16:9 viewport. draw is 61_stats.asm's dbg_draw_overlay, pt_flags the playtest
 * notice/tag test (0 in other flavours), st_x1 / viewport_full / cap_state / hd the asm cells of 61 / 30 / 60 / 30. */
void pp_dbg_overlay_late_c(void (*draw)(void), u32 (*pt_flags)(void), u32 hd, u32 cap_state, u32 *st_x1,
                           const u32 *viewport_full)
{
    if (!cap_state) {                     /* no capture prompt: only the playtest notice or the stats overlay draws */
        if (!(pt_flags && pt_flags()) && !(pf_ov_lv | set_pstats)) return;
    }
    if (!hd) {
        *st_x1 = 632;
        draw();
        return;
    }
    {
        volatile u32 *bounds = (volatile u32 *)0x2FC6F4;   /* Halo's UI bounds pair */
        u32 b0 = bounds[0], b1 = bounds[1];
        bounds[0] = 0;
        bounds[1] = 0x050002D0u;           /* #1411: 1280x720 native HD UI canvas (~12.5% smaller, sharper font across 720p/1080i/1080i field) */
        *st_x1 = 1272u;                    /* full right edge (8 UI px left/right margin; proportional ov_wrap prevents clipping) */
        ((void (PP_STD *)(const u32 *))0x1817F0)(viewport_full);   /* D3D_SetViewport, stdcall */
        draw();
        bounds[1] = b1;
        bounds[0] = b0;
        ((void (PP_STD *)(const u32 *))0x1817F0)(viewport_full);
    }
}

/* Split screen in 480P WIDE / DYN (the hybrid path did not run because there are 2+ views): stretch the logical
 * image to the full screen once, right before presenting. hy_upscale is the 35_hybrid_480w.asm stub (EAX = 1
 * done / 0 no temp surface, every other register kept); ir is 30_res_modes.asm's g_ir, pp_ms g_pp's
 * MultiSampleType word. */
void pp_late_upscale_c(u32 (*hy_upscale)(void), u32 *ir, u32 pp_ms)
{
    if (g_hy_active) return;              /* hybrid already upscaled (single window) */
    if (g_res_cur != 6 && g_res_cur != 2) return;   /* DYN_MODE / HY_MODE (480P WIDE) only */
    if (!*ir) return;
    if (!(pp_ms & 0x1000)) return;        /* multisample only (1x1 copy type is fine) */
    if (!hy_upscale()) return;
    g_resolve_push = 0;
    *ir = 0;                              /* aa_copy_hook: no texcoord scaling this Present */
    g_late_up = 1;
}

/* After Present copied 1:1, back to IR state. */
void pp_late_up_restore_c(u32 *ir)
{
    if (g_late_up) {
        g_late_up = 0;
        *ir = 1;
    }
}

/* VSYNC: D3D reads the device's presentation interval (dev+0x2B64, copied from pp+0x30 by InitFB) on every
 * Present: 0x80000000 IMMEDIATE flips without waiting for vblank; ON = Halo's own interval (boot pp; 1 if that
 * was IMMEDIATE); SOFT / ADAPTIVE flip a late frame at once (no V-sync OFF, D-arch-77). The AA/copy Present
 * always takes D3D's 2-front path; only its flip argument (pp_flip_arg, patched into stock code by the stub
 * under CR0.WP) follows the option. phys_h is g_cur_physH, boot_interval g_boot_pp's interval word, tl_late
 * the TELEM late flag cell (0 in other flavours).
 * Late = the vblank counter already reached Halo's target vblank for this frame (0x2E3660; the throttle
 * 0xBB060 waited until target-1), so an on-vblank flip would show it one refresh late. ADAPTIVE: late frames
 * flip immediately (one tear). SOFT: only while the beam is still in the vblank / top ~10% of the picture
 * (time since the vblank interrupt, vbl_hook), where the tear is barely visible. Loading-screen and Bink
 * frames are not game frames: always v-synced, never late. The frame-rate target word is written every frame
 * (30, or 60 with set_fps; never -1, never predicted). */
/* PP_VSYNC_BEGIN (tools/hosttest/h1386_ui_flash_test.go compiles this block as is) */
static inline u32 pp_vsync_tear_c(u32 phys_h, u32 res_cur, u32 mode, u32 late, u32 soft_ok)
{
    /* #1386: Never issue IMMEDIATE (0x80000000) mid-field flips on regular interlaced 1080i
     * (phys_h >= 1080 && res_cur != 7): keeps TB_DEV_NUMBUFS = 3, FLIP = 0.0 ms, vbl_mid_neq = 0
     * without flipping scanout onto retiring NV2A compressed tiles. Progressive modes (480p/720p)
     * and 1080I FIELD (phys_h == 540, res_cur == 7) keep ADAPTIVE/SOFT tearing. */
    u32 prog_ok = (u32)(phys_h < 1080u) | (u32)(res_cur == 7u);
    u32 want = (u32)(mode == 2u) | ((u32)(mode == 1u) & soft_ok);
    return late & prog_ok & want;
}
/* PP_VSYNC_END */

void pp_vsync_apply_c(u32 phys_h, u32 boot_interval, u8 *tl_late)
{
    u32 mode = set_vsync, late = 0, tear, interval, soft_lim;
    u32 bink = (u32)(*(volatile const u8 *)0x2E3190 != 0u) & (u32)(*(volatile const u32 *)0x2E3198 != 0u);
    u32 bink_or_load = (u32)(g_loading_seen != 0u) | bink;
    if (mode > 2) mode = 0;               /* 0 on, 1 soft, 2 adaptive */
    if (phys_h >= 1080 || g_res_cur == 7u) { /* #1189/#1339/#1381/#1386: force 1u during Bink/loading so intro.bik never stutters at 1080i 30 FPS */
        u32 div1 = bink_or_load | (u32)(g_res_cur == 7u) | (u32)(set_fps == 1u);
        *(volatile u32 *)(0x18F800u + 0x230Cu) = 2u - div1;
    }
    if (bink_or_load)
        mode = 0;                         /* loading / Bink: not a game frame */
    else if ((s32)(*(volatile const u32 *)0x1F8C80 - *(volatile const u32 *)0x2E3660) >= 0)
        late = 1;
    *(volatile u16 *)0x1F8C98 = (g_res_cur == 7u || set_fps) ? 60 : 0;   /* Halo's next-frame throttle target (1080i field locks 60 FPS) */
    g_pw_wait = 0;                        /* limiter/vblank measurement boundary */
    if (tl_late) *tl_late = (u8)late;
    soft_lim = g_vbl_lim;
    tear = pp_vsync_tear_c(phys_h, g_res_cur, mode, late,
                           (u32)(soft_lim != 0u) & (u32)((pf_now() - g_vbl_tsc) < soft_lim));
    if (tear) {
        PF_COUNT(TEAR);
        interval = 0x80000000;
        pp_flip_arg = 0x300;              /* AA path flip: immediate */
    } else {
        pp_flip_arg = 0x304;              /* ... on vblank */
        interval = boot_interval;
        if (interval == 0x80000000) interval = 1;
    }
    *(volatile u32 *)(0x18F800 + 0x2B64) = interval;   /* D3D_DEV presentation interval */
}

#ifdef TELEM
u32 pp_now_c(void) { return pf_now(); }   /* the frame-start stamp the stub hands telem_frame_start in EBP */
#endif

/* Vblank interrupt callback: keep the TSC of the last vblank + the refresh period (for SOFT's tear window).
 * Periods outside 12..25 ms (50 / 60 Hz) are rejected; the window is vblank + top ~10% of the active lines. */
void pp_vbl_tick_c(void)
{
    u32 now = pf_now(), per = now - g_vbl_tsc;
    g_vbl_tsc = now;
    if (per < pf_tsc_us * 12000u || per > pf_tsc_us * 25000u) return;
    g_vbl_per = per;
    g_vbl_lim = (per >> 3) + (per >> 6);  /* ~12.5% + 1.5% of the period */
}

/* Present post-flip pieces (the call sequence itself stays in the stub). */
#ifdef PLAYTEST                           /* SHB_DEV is a playtest/dev owner-test build; dev implies PLAYTEST */
void pp_shb_chosen_c(u32 chosen)          /* SHB_DEV: a batch mode was chosen with the arena off */
{
    if (chosen && g_res_pending == 0xFFFFFFFFu) g_res_pending = g_res_cur;   /* same-mode switch after the next Present */
}
#endif
void pp_resolve_latch_c(void)             /* stats: resolves / hybrid this frame */
{
    H7_FLIGHT_LOG(H7_FLIGHT_CAT_FRAME, 3u, g_resolve_frame_n, g_res_cur, pf_now());
    g_resolve_last_n = g_resolve_frame_n;
    g_resolve_frame_n = 0;
}
/* Post-dbg_present_tick frame-end safe point (#1206 Slice 3): runs strictly after
 * occ_pub -> occ_restore() so MEM_LIFE_FRAME culler scratch can be cleared cleanly
 * before mem_frame_tick() reclaims the frame bump arena. */
void pp_frame_end_c(void)
{
    occ_arena_end_frame();
    mem_frame_tick();
}
s32 pp_res_take_c(u32 boot_pp0)           /* a pending mode switch: return mode (>= 0), or -1 if none / no boot_pp */
{
    u32 m = g_res_pending;
    if (m == 0xFFFFFFFFu) return -1;
    g_res_pending = 0xFFFFFFFFu;
    return boot_pp0 ? (s32)m : -1;        /* never captured -> can't reset */
}
#ifdef PLAYTEST
u32 pp_wd_beat_arg_c(void)                /* #763 S2 heartbeat: a loading screen or a Bink movie = the long limit */
{
    return g_loading_seen |
           ((*(volatile const u8 *)0x2E3190 && *(volatile const u32 *)0x2E3198) ? 1u : 0u);
}
#endif

/* Elastic CONTINUOUS interpolation pools (#1344, #95, MEM_FLAG_USAGE_FLOOR):
 * 0 B allocated in main menu (STK_MAP_TYPE == 2) or locked 30 FPS (!set_fps && g_res_cur != 7).
 * In gameplay: fixed tables = 98,304 B (ip_prev 48 KB + ip_svl 32 KB + ip_seen 16 KB);
 * remaining bytes scale ip_pool + ip_save continuously at 104 B/node (13*4*2). */
#define PP_IP_MAXOBJ      2048u
#define PP_IP_SEEN_BYTES  (8u << 11)
#define PP_IP_FIXED_B     (PP_IP_MAXOBJ * (24u + 16u) + PP_IP_SEEN_BYTES) /* 98,304 B (96 KB) */
#define PP_IP_MIN_BYTES   (160u << 10)
#define PP_IP_MAX_BYTES   (676u << 10)
#define PP_IP_MAX_FLOATS  65536u
#define PP_IP_NODE_BYTES  (13u * 4u * 2u) /* 104 B/node */

struct ip_hdr {
    u8  prev[PP_IP_MAXOBJ * 24u];
    u8  svl[PP_IP_MAXOBJ * 16u];
    u8  seen[PP_IP_SEEN_BYTES];
};
_Static_assert(sizeof(struct ip_hdr) == PP_IP_FIXED_B, "ip_hdr exact fixed prefix");
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, PP_IP_MIN_BYTES, PP_IP_MIN_BYTES,
                 PP_IP_MAX_BYTES, 0u, MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR, sizeof(struct ip_hdr), PQ_IP);

static mem_handle_t pp_h_ip;

/* IP_CONT_BEGIN (compiled directly by tools/hosttest/ip_pools_test.go) */
static u32 pp_ip_floats_for_bytes(u32 granted)
{
    u32 nodes, nf;
    if (granted <= PP_IP_FIXED_B) return 0u;
    nodes = (granted - PP_IP_FIXED_B) / PP_IP_NODE_BYTES;
    nf = nodes * 13u;
    return nf > PP_IP_MAX_FLOATS ? PP_IP_MAX_FLOATS : nf;
}
static u32 pp_ip_bytes_for_nodes(u32 nodes)
{
    return PP_IP_FIXED_B + nodes * PP_IP_NODE_BYTES;
}
/* IP_CONT_END */

static void pp_ip_clear(void)
{
    ip_prev = 0; ip_svl = 0; ip_seen = 0; ip_pool = 0; ip_save = 0;
    ip_ready = 0; ip_nsv = 0; ip_pool_n = 0; ip_save_n = 0;
}

/* #1351/#1359/#1360/#95: IoC on_rebind callback; preserves struct ip_hdr (0..96 KB) across reloc. */
static void pp_ip_rebind(void *base, uint32_t granted, void *ctx)
{
    struct ip_hdr *h = (struct ip_hdr *)base;
    u32 nf, fresh;
    u8 *p;
    (void)ctx;
    if (!base || granted <= PP_IP_FIXED_B) { pp_ip_clear(); return; }
    nf = pp_ip_floats_for_bytes(granted);
    fresh = (!ip_prev || nf < ip_tick_nodes * 13u);
    ip_nsv = 0;
    ip_prev = (struct ip_ent *)h->prev; ip_svl = (struct ip_sv *)h->svl; ip_seen = (u32 *)h->seen;
    if (fresh) {
        ip_ready = 0;
        memset(h->prev, 0, sizeof h->prev);
        memset(h->seen, 0, sizeof h->seen);
    }
    p = (u8 *)base + sizeof(struct ip_hdr);
    ip_pool = (float *)p; p += nf * 4u;
    ip_save = (float *)p;
    ip_pool_n = nf;
    ip_save_n = nf;
}

__attribute__((noinline)) u32 pp_ip_need_nodes(u32 nodes)
{
    return (pp_h_ip.id && mem_need(&pp_h_ip, nodes + 32u) != 0) ? 1u : 0u;
}

void pp_ip_map_teardown(void) /* called from ui_map_load_hook before MAP_LOAD_FUNC (MEM_LIFE_MAP) */
{
    if (pp_h_ip.id) mem_release(&pp_h_ip);
    pp_ip_clear();
    ip_alloc_failed = 0;
}

void pp_ip_render_pre_c(u32 ip_en)
{
    u32 active = pp_ip_active(ip_en);
    ip_low = g_ip_low;
    ip_on = active;
    if (!active) {
        if (pp_h_ip.id) pp_ip_map_teardown();
        return;
    }
    if (ip_alloc_failed) return;
    if (!ip_prev) {
        static const mem_client_desc_t d = {
            .contract = { .req = { 0xC114u, 64u, PP_IP_MIN_BYTES, PP_IP_MIN_BYTES, PP_IP_MAX_BYTES,
                (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR), (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU,
                (u8)MEM_OOM_DEGRADE, 0u }, .step_bytes = 0u,
                .profile = (u8)MEM_PROFILE_CONTINUOUS, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0u },
            .fixed_hdr_bytes = sizeof(struct ip_hdr), .elem_bytes = PP_IP_NODE_BYTES, .grow_quantum = 4096u,
            .disk_max_bytes = 0u, .on_rebind = pp_ip_rebind, .ctx = 0,
            .client_id = 0xC114u, .pf_stage = PQ_IP, .domain = GOV_DOM_CPU_CACHE, .base_prio = MEM_PRIO_DEFAULT
        };
        if (mem_bind_client(&pp_h_ip, &d) > (u32)MEM_ST_DEGRADED) ip_alloc_failed = 1;
        return;
    }
    (void)mem_need(&pp_h_ip, ip_tick_nodes > ip_st.nodes ? ip_tick_nodes : ip_st.nodes);
}

#pragma GCC pop_options
