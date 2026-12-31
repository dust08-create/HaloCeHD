/* gpu_refl.c - #1004 Slice 3: Owned Planar Reflection Core (module: gpu; #included by gpu_rs.c
 * in the occ.c unity build in every flavour).
 *
 * Design:
 *  - Continuous LOW_DMA (<64 MiB WC) memory contract `refl_rt` (MEM_PROFILE_CONTINUOUS,
 *    MEM_FLAG_FENCE_DEFER, 0 B floor -> 512 KiB target -> 1,536 KiB max; priority 96 below
 *    fb_pool and culler clients; zero static BSS arrays).
 *  - Single contiguous allocation holds Color_refl (D3DFMT_LIN_R5G6B5, 2 Bpp, 64 B pitch) +
 *    4 KiB page-aligned Z_refl (D3DFMT_LIN_D24S8 4 Bpp Z24-only default, or D3DFMT_LIN_D16
 *    2 Bpp for A/B grazing test), padded by +4 px on both axes for zero-cost, zero-blur
 *    4x4 silicon Bayer dither rotation (NV097_SET_DITHER_ENABLE RS[65] = 0x40310, verified
 *    from stock 0x1F08C8 table).
 *  - Pure i686/SSE1-safe integer math (general-regs-only, zero 64-bit div, zero STEPPED rungs):
 *    strictly enforces (pitch_w * (h + 4) * bpp) <= total_bytes <= granted_bytes.
 *  - Option C zero-stencil depth-push portal mask (no-stencil & gpu-shadow compliant):
 *      1. Clear Z_refl to 0.0f (NEAR; clear_mask bit 0x02 stencil is ALWAYS 0).
 *      2. Draw mirror portal quads with ColorWrite=0, ZEnable=1, ZFunc=ALWAYS, ZWrite=1,
 *         TF_RS_SEN=0, SetViewport(MinZ=1.0f, MaxZ=1.0f) -> writes Z=1.0 strictly inside
 *         mirror silhouette with zero VS edits.
 *      3. Restore SetViewport(MinZ=0.0f, MaxZ=1.0f), ColorWrite=RGB, ZFunc=LESSEQUAL,
 *         DITHER=1 -> NV2A Early-Z rejects every reflected-world pixel outside silhouette.
 *  - Mip LOD push-down (+1.0f..+1.5f + 1X trilinear via g_tfl_eff / TFL_DEV_LODBIAS +
 *    TFL_DIRTY |= 0x10u on entry/exit, #1449 pattern) and model LOD push-down via RE-verified
 *    render_frustum_px_y (0x002FED6C -> 0x05A430 -> 0x0A26B0 LOD loop 0x0A27F2..0x0A281B).
 *  - Stock mirror pipeline stays intact behind `refl_own` (default 0) + `refl_parity_mode`
 *    so Slice 4 can run apples-to-apples parity A/B benchmarks at identical 16-bit R5G6B5
 *    and identical WxH before deleting any stock code. */

/* GPU_REFL_PROD_BEGIN (tools/hosttest/gpu_refl_test.go compiles this exact block verbatim) */
#ifndef H7_REFL_HOSTTEST
#define REFL_GR     __attribute__((target("general-regs-only"), optimize("Os")))
#define REFL_X87    __attribute__((target("no-sse,no-mmx"), noinline, optimize("Os")))
#define REFL_X87_FN static
#else
#define REFL_GR
#define REFL_X87
#define REFL_X87_FN static inline
#endif

#define REFL_ZFMT_D24S8          0u    /* LIN_D24S8 (4 Bpp, Z24-only, S8 untouched -> 6 Bpp total) */
#define REFL_ZFMT_D16            1u    /* LIN_D16   (2 Bpp -> 4 Bpp total) */

#define REFL_MIN_W               160u
#define REFL_MIN_H               96u
#define REFL_MAX_W               1280u
#define REFL_MAX_H               720u
#define REFL_PAD_PX              4u    /* +4 px for 4x4 temporal Bayer jitter (dx, dy in 0..3) */
#define REFL_PITCH_PX_ALN        32u   /* 32 px * 2 Bpp = 64 B NV2A linear pitch alignment */
#define REFL_MIN_PITCH_W         (((REFL_MIN_W + REFL_PAD_PX) + (REFL_PITCH_PX_ALN - 1u)) & ~(REFL_PITCH_PX_ALN - 1u))
#define REFL_Z_PAGE_ALN          4096u /* 4 KiB page alignment for Z_refl base inside refl_rt */
#define REFL_TARGET_BYTES        (512u  << 10)  /* 512 KiB initial target (safe in 4 MiB LOW_DMA alongside culler/pbj) */
#define REFL_MAX_BYTES           (1536u << 10)  /* 1,536 KiB hard ceiling (640x360 D24S8 = 1,435.5 KiB; >=2.5 MiB LOW_DMA headroom) */
#define REFL_IDLE_RELEASE_FRAMES 60u            /* release to 0 B after 60 frames with 0 visible mirrors */
#define REFL_RETIRE_FRAMES       3u             /* 3-frame GPU drain (covers 2-in-flight triple buffering) */

#define REFL_MEM_PRIO            96u   /* elastic priority below fb_pool and culler clients */
#define REFL_OWN_ID              0x6101u

/* Halo D3D8 render-state constants (RS[65] = 0x40310 NV097_SET_DITHER_ENABLE verified at 0x1F08C8;
 * RS[0x83] = D3DRS_EDGEANTIALIAS NV097 SET_LINE/POLY_SMOOTH_ENABLE). */
#define REFL_RS_DITHER           65u
#define REFL_RS_EDGEAA           0x83u
#define REFL_CMP_LESSEQUAL       0x203u
#define REFL_CMP_ALWAYS          0x207u
#define REFL_CW_RGB              0x00010101u

/* Option C zero-stencil depth-push state machine states & events. */
#define REFL_ST_IDLE             0u
#define REFL_ST_PORTAL_PUSH      1u
#define REFL_ST_WORLD_DRAW       2u

#define REFL_EV_PORTAL_BEGIN     1u
#define REFL_EV_WORLD_BEGIN      2u
#define REFL_EV_PASS_END         3u

struct refl_rt_layout {
    u32 w;             /* active reflection render width  (160..1280) */
    u32 h;             /* active reflection render height (96..720, even) */
    u32 pitch_w;       /* padded surface width in pixels (multiple of 32, >= w + 4) */
    u32 h_pad;         /* padded surface height in pixels (h + 4) */
    u32 bpp;           /* total bytes/pixel (6 for D24S8, 4 for D16) */
    u32 color_pitch;   /* R5G6B5 row pitch in bytes (pitch_w * 2, multiple of 64) */
    u32 z_pitch;       /* Z_refl row pitch in bytes (pitch_w * z_bpp, multiple of 64) */
    u32 z_offset;      /* 4 KiB-aligned byte offset of Z_refl from allocation base */
    u32 z_bytes;       /* Z_refl surface byte size */
    u32 total_bytes;   /* z_offset + z_bytes (strictly <= granted_bytes) */
};

struct refl_ctrl {
    u32 idle_frames;         /* consecutive frames with no visible mirror */
    u32 bayer_phase;         /* 0..15 monotonic 4x4 Bayer phase */
    u32 bayer_dx;            /* active viewport / UV texel X offset (0..3) */
    u32 bayer_dy;            /* active viewport / UV texel Y offset (0..3) */
    u32 want_release;        /* 1 when zero-mirror decay asks for 0 B release */
    u32 saved_dev_lodbias;   /* saved GC_DEV+0x50C global mip LOD bias float bits */
    u32 saved_frustum_px_y;  /* saved 0x002FED6C render_frustum_px_y float bits */
    u8  saved_tfl_eff;       /* saved g_tfl_eff manual AF enable */
    u8  mip_pushed;          /* 1 while reflection mip bias + 1X trilinear active */
    u8  lod_pushed;          /* 1 while reflection model LOD scale active */
    u8  pad0;
};

struct refl_dp_cmd {
    u32 clear_mask;    /* 0x01 (Z only) or 0xF1 (ARGB+Z); stencil bit 0x02 is ALWAYS 0 */
    u32 clear_z_bits;  /* 0x00000000 (0.0f NEAR) on portal push */
    u32 portal_z_bits; /* 0x3F800000 (1.0f FAR -> D3D_LoadPassthroughProgram * ZScale = Z_MAX) */
    u32 vp[6];         /* { x, y, w, h, minz_bits, maxz_bits } */
    u32 rs_cwrite;
    u32 rs_zen;
    u32 rs_zfunc;
    u32 rs_zwrite;
    u32 rs_sen;        /* ALWAYS 0 (no-stencil) */
    u32 rs_dither;
    u32 push_lod_mip;  /* 1 on WORLD_BEGIN, 0 otherwise */
    u32 pop_lod_mip;   /* 1 on PASS_END if previously pushed */
};

struct refl_dp_sm {
    u32 state;
    u32 pushed_lod_mip;
};

/* Safe GPU-drain lifecycle state for live refl_own / refl_zfmt transitions (0-crash guarantee). */
struct refl_life {
    u32 active_zfmt;      /* zfmt currently baked into bound refl_z_surf */
    u32 retire_left;      /* frames remaining before GPU is guaranteed drained (0..3) */
    u32 reconfig_pending; /* 1 while draining for a live zfmt change */
    u32 release_pending;  /* 1 while draining for refl_own=0 or zero-mirror idle release */
};

/* Pure 32-bit integer square root: returns floor(sqrt(x)), zero 64-bit div, zero FPU/SSE. */
REFL_GR static inline u32 refl_isqrt_u32(u32 x)
{
    u32 res = 0u;
    u32 bit = 1u << 30;
    while (bit > x) bit >>= 2;
    while (bit != 0u) {
        if (x >= res + bit) {
            x -= res + bit;
            res = (res >> 1) + bit;
        } else {
            res >>= 1;
        }
        bit >>= 2;
    }
    return res;
}

/* Effective main-target ceiling: never supersamples main FB; 1080I FIELD (res_cur==7 or 1920x540)
 * maps to progressive 16:9 1280x720 ceiling (D-geaa-12). */
REFL_GR static inline void refl_clamp_main_dims(u32 main_w, u32 main_h, u32 res_cur, u32 *out_w, u32 *out_h)
{
    u32 cw = main_w, ch = main_h;
    if (res_cur == 7u || (cw > REFL_MAX_W && ch == 540u)) {
        cw = REFL_MAX_W;
        ch = REFL_MAX_H;
    }
    if (cw > REFL_MAX_W) cw = REFL_MAX_W;
    if (ch > REFL_MAX_H) ch = REFL_MAX_H;
    if (cw < REFL_MIN_W) cw = REFL_MIN_W;
    if (ch < REFL_MIN_H) ch = REFL_MIN_H;
    *out_w = cw;
    *out_h = ch & ~1u;
}

/* Compute exact surface geometry & byte sizes for (w, h, z_fmt). Returns 1 on valid, 0 otherwise. */
REFL_GR static inline u32 refl_layout_for_wh(u32 w, u32 h, u32 z_fmt, struct refl_rt_layout *out)
{
    u32 z_bpp, bpp, pitch_w, h_pad, c_pitch, z_pitch, c_bytes, z_off, z_bytes;
    if (!out || w < REFL_MIN_W || w > REFL_MAX_W || h < REFL_MIN_H || h > REFL_MAX_H) {
        if (out) {
            out->w = out->h = out->pitch_w = out->h_pad = 0u;
            out->bpp = out->color_pitch = out->z_pitch = 0u;
            out->z_offset = out->z_bytes = out->total_bytes = 0u;
        }
        return 0u;
    }
    z_bpp = (z_fmt == REFL_ZFMT_D16) ? 2u : 4u;
    bpp = 2u + z_bpp;
    h &= ~1u;
    pitch_w = ((w + REFL_PAD_PX) + (REFL_PITCH_PX_ALN - 1u)) & ~(REFL_PITCH_PX_ALN - 1u);
    h_pad = h + REFL_PAD_PX;
    c_pitch = pitch_w * 2u;
    z_pitch = pitch_w * z_bpp;
    c_bytes = c_pitch * h_pad;
    z_off = (c_bytes + (REFL_Z_PAGE_ALN - 1u)) & ~(REFL_Z_PAGE_ALN - 1u);
    z_bytes = z_pitch * h_pad;

    out->w = w;
    out->h = h;
    out->pitch_w = pitch_w;
    out->h_pad = h_pad;
    out->bpp = bpp;
    out->color_pitch = c_pitch;
    out->z_pitch = z_pitch;
    out->z_offset = z_off;
    out->z_bytes = z_bytes;
    out->total_bytes = z_off + z_bytes;
    return 1u;
}

/* Continuous RT sizing from granted_bytes (pure 32-bit integer, zero 64-bit div, zero STEPPED).
 * Strictly guarantees (pitch_w * (h + 4) * bpp) <= total_bytes <= granted_bytes.
 * In parity_mode, pins to exact stock quarter (cap_w/2 x cap_h/2) if it fits, else degrades
 * continuously so mid-frame shrinks never overrun granted_bytes. Returns 1 on fit, 0 on 0 B/too small. */
REFL_GR static inline u32 refl_calc_rt_size(u32 granted_bytes, u32 main_w, u32 main_h,
                                            u32 res_cur, u32 z_fmt, u32 parity_mode,
                                            struct refl_rt_layout *out)
{
    u32 cap_w, cap_h, z_bpp, bpp, avail_px, aspect_q8, prod_px, w_raw;
    u32 max_pitch_w, pitch_w, w, h, max_h_fit;
    struct refl_rt_layout lay;

    if (!out) return 0u;
    out->w = out->h = out->pitch_w = out->h_pad = 0u;
    out->bpp = out->color_pitch = out->z_pitch = 0u;
    out->z_offset = out->z_bytes = out->total_bytes = 0u;
    if (granted_bytes == 0u || main_w == 0u || main_h == 0u) return 0u;

    refl_clamp_main_dims(main_w, main_h, res_cur, &cap_w, &cap_h);
    z_bpp = (z_fmt == REFL_ZFMT_D16) ? 2u : 4u;
    bpp = 2u + z_bpp;

    /* Parity A/B lock: match live stock Halo720 quarter RT (res_switch.c:659 / gpu_arena.c:209):
     * main_w/2 x main_h/2 = 640x360 at 720p/1080i, 320x240 at 480p. */
    if (parity_mode != 0u) {
        u32 pw = cap_w >> 1;
        u32 ph = (cap_h >> 1) & ~1u;
        if (pw < REFL_MIN_W) pw = REFL_MIN_W;
        if (ph < REFL_MIN_H) ph = REFL_MIN_H;
        if (refl_layout_for_wh(pw, ph, z_fmt, &lay) && lay.total_bytes <= granted_bytes) {
            *out = lay;
            return 1u;
        }
    }

    /* Quick fail-closed check against minimum active 160x96 layout. */
    if (!refl_layout_for_wh(REFL_MIN_W, REFL_MIN_H, z_fmt, &lay) || lay.total_bytes > granted_bytes) {
        return 0u;
    }

    /* Pure 32-bit aspect-preserving continuous target width:
     *   avail_px = granted_bytes / bpp (<= ~1.5M for 6 MiB)
     *   aspect_q8 = (cap_w << 8) / cap_h (<= 600)
     *   prod_px = ((avail_px >> 4) * aspect_q8) >> 4  (zero u32 overflow!) */
    avail_px = granted_bytes / bpp;
    aspect_q8 = (cap_w << 8) / cap_h;
    prod_px = ((avail_px >> 4) * aspect_q8) >> 4;
    w_raw = refl_isqrt_u32(prod_px);
    if (w_raw < REFL_MIN_W) w_raw = REFL_MIN_W;
    if (w_raw > cap_w) w_raw = cap_w;

    max_pitch_w = ((cap_w + REFL_PAD_PX) + (REFL_PITCH_PX_ALN - 1u)) & ~(REFL_PITCH_PX_ALN - 1u);
    pitch_w = ((w_raw + REFL_PAD_PX) + (REFL_PITCH_PX_ALN - 1u)) & ~(REFL_PITCH_PX_ALN - 1u);
    if (pitch_w < REFL_MIN_PITCH_W) pitch_w = REFL_MIN_PITCH_W;
    if (pitch_w > max_pitch_w) pitch_w = max_pitch_w;

    for (;;) {
        max_h_fit = avail_px / pitch_w;
        if (max_h_fit >= REFL_MIN_H + REFL_PAD_PX) {
            h = max_h_fit - REFL_PAD_PX;
            if (h > cap_h) h = cap_h;
            h &= ~1u;
            w = pitch_w - REFL_PAD_PX;
            if (w > cap_w) w = cap_w;
            if (w >= REFL_MIN_W && h >= REFL_MIN_H) {
                /* Trim h by 2 px if 4 KiB Z alignment pushed total_bytes slightly past granted_bytes. */
                while (h >= REFL_MIN_H) {
                    if (refl_layout_for_wh(w, h, z_fmt, &lay) &&
                        lay.total_bytes <= granted_bytes &&
                        lay.pitch_w * lay.h_pad * bpp <= granted_bytes) {
                        *out = lay;
                        return 1u;
                    }
                    if (h < REFL_MIN_H + 2u) break;
                    h -= 2u;
                }
            }
        }
        if (pitch_w <= REFL_MIN_PITCH_W) break;
        pitch_w -= REFL_PITCH_PX_ALN;
    }

    /* Final fallback to minimum 160x96 if it fits. */
    if (refl_layout_for_wh(REFL_MIN_W, REFL_MIN_H, z_fmt, &lay) && lay.total_bytes <= granted_bytes) {
        *out = lay;
        return 1u;
    }
    return 0u;
}

/* Real live demand calculation for mem_need() (never passes granted_bytes!).
 * Returns 0 B when map has no mirror or visible mirror bbox is empty, and latches
 * st->want_release once idle_frames reaches REFL_IDLE_RELEASE_FRAMES (or immediately on
 * non-mirror maps) so the grant releases cleanly to 0 B. */
REFL_GR static inline u32 refl_demand_bytes(struct refl_ctrl *st, u32 has_mirror,
                                            u32 vis_w, u32 vis_h,
                                            u32 main_w, u32 main_h, u32 res_cur,
                                            u32 z_fmt, u32 parity_mode)
{
    u32 cap_w, cap_h, req_w, req_h;
    struct refl_rt_layout lay;

    if (!st) return 0u;
    if (has_mirror == 0u || vis_w == 0u || vis_h == 0u || main_w == 0u || main_h == 0u) {
        if (st->idle_frames < 0xFFFFFFFFu) st->idle_frames++;
        st->want_release = (u32)(has_mirror == 0u || st->idle_frames >= REFL_IDLE_RELEASE_FRAMES);
        return 0u;
    }

    st->idle_frames = 0u;
    st->want_release = 0u;
    refl_clamp_main_dims(main_w, main_h, res_cur, &cap_w, &cap_h);
    if (parity_mode != 0u) {
        req_w = cap_w >> 1;
        req_h = (cap_h >> 1) & ~1u;
    } else {
        req_w = vis_w;
        req_h = vis_h;
    }
    if (req_w < REFL_MIN_W) req_w = REFL_MIN_W;
    if (req_w > cap_w) req_w = cap_w;
    if (req_h < REFL_MIN_H) req_h = REFL_MIN_H;
    if (req_h > cap_h) req_h = cap_h;
    req_h &= ~1u;

    if (!refl_layout_for_wh(req_w, req_h, z_fmt, &lay)) return 0u;
    if (lay.total_bytes > REFL_MAX_BYTES) return REFL_MAX_BYTES;
    return lay.total_bytes;
}

/* Temporal 4x4 Bayer jitter rotation (zero-cost, zero-blur on NV2A fixed silicon Bayer matrix):
 *  - Locked to (0, 0) when bench_det != 0 (xbx bench determinism).
 *  - In 1080I FIELD (res_cur == 7), gated strictly on dvbl == 1 (locks to (0,0) on missed VBlank).
 *  - Otherwise cycles all 16 (dx, dy) in [0..3]x[0..3]. */
REFL_GR static inline void refl_bayer_step(struct refl_ctrl *st, u32 res_cur, u32 dvbl, u32 bench_det)
{
    if (!st) return;
    if (bench_det != 0u || (res_cur == 7u && dvbl != 1u)) {
        st->bayer_dx = 0u;
        st->bayer_dy = 0u;
        return;
    }
    st->bayer_dx = 0u; /* NV2A linear tex base is 64B-aligned: vertical dy only (exact via refl_tex_bayer_va) */
    st->bayer_dy = st->bayer_phase & 3u;
    st->bayer_phase = (st->bayer_phase + 1u) & 3u;
}

/* Convert Q4 mip LOD bias (e.g. 16 = +1.0f, 20 = +1.25f, 24 = +1.5f; clamped to NV2A [0..15.9375])
 * to exact IEEE-754 float32 bits using pure integer ops (zero FPU/SSE). */
REFL_GR static inline u32 refl_mip_bias_bits(u32 bias_q4)
{
    u32 q, msb, exp, mant;
    if (bias_q4 == 0u) return 0u;
    q = bias_q4 > 255u ? 255u : bias_q4; /* max +15.9375f < NV2A +15.99f cap */
    msb = 7u;
    while (msb > 0u && !(q & (1u << msb))) msb--;
    /* Value is q * 2^-4 = (q * 2^(23 - msb)) * 2^(msb - 4 - 23). */
    exp = 127u + msb - 4u;
    mant = (q << (23u - msb)) & 0x7FFFFFu;
    return (exp << 23) | mant;
}

/* Scale render_frustum_px_y (0x002FED6C) by 16 / clamp(lod_scale_q4, 16..32) (1.0x..2.0x push-down).
 * Pure x87 (no-sse,no-mmx) so asm/C callers need no occ_xsave. */
REFL_X87 REFL_X87_FN u32 refl_scale_px_y_bits(u32 orig_bits, u32 lod_scale_q4)
{
    u32 q = lod_scale_q4;
    float orig_f, scaled_f;
    u32 out_bits;
    if (q < 16u) q = 16u;
    if (q > 32u) q = 32u;
    if (q == 16u || orig_bits == 0u) return orig_bits;
    __builtin_memcpy(&orig_f, &orig_bits, 4u);
    scaled_f = orig_f * (16.0f / (float)q);
    __builtin_memcpy(&out_bits, &scaled_f, 4u);
    return out_bits;
}

/* Option C zero-stencil depth-push state machine:
 *   IDLE -> PORTAL_PUSH (Z_refl clear 0.0f NEAR, ColorWrite=0, ZFunc=ALWAYS, ZWrite=1,
 *                        MinZ=0.0f MaxZ=1.0f so XYZRHW passthrough 0x183DB0 scales v.z=1.0f
 *                        by ZScale to exact Z_MAX without degenerate CLIP_MIN==CLIP_MAX clipping)
 *        -> WORLD_DRAW  (MinZ=0.0f, MaxZ=1.0f, ColorWrite=RGB, ZFunc=LESSEQUAL, DITHER=1, LOD/mip push)
 *        -> IDLE        (restore LOD/mip, exact zero-stencil invariant throughout).
 * Returns 1 on valid transition, 0 (fail-closed) on invalid transition/bounds. */
REFL_GR static inline u32 refl_dp_step(struct refl_dp_sm *sm, u32 ev,
                                       const struct refl_rt_layout *lay,
                                       u32 dx, u32 dy, u32 clear_color,
                                       struct refl_dp_cmd *cmd)
{
    u32 i;
    if (!sm || !cmd) return 0u;
    cmd->clear_mask = 0u; cmd->clear_z_bits = 0u; cmd->portal_z_bits = 0u;
    for (i = 0u; i < 6u; i++) cmd->vp[i] = 0u;
    cmd->rs_cwrite = 0u; cmd->rs_zen = 0u; cmd->rs_zfunc = 0u;
    cmd->rs_zwrite = 0u; cmd->rs_sen = 0u; cmd->rs_dither = 0u;
    cmd->push_lod_mip = 0u; cmd->pop_lod_mip = 0u;

    if (ev == REFL_EV_PORTAL_BEGIN) {
        if (sm->state != REFL_ST_IDLE || !lay || lay->w < REFL_MIN_W || lay->h < REFL_MIN_H) return 0u;
        if (dx > 3u || dy > 3u || dx + lay->w > lay->pitch_w || dy + lay->h > lay->h_pad) return 0u;
        cmd->clear_mask    = clear_color ? 0xF1u : 0x01u; /* Z only or ARGB+Z; bit 0x02 stencil ALWAYS 0 */
        cmd->clear_z_bits  = 0x00000000u;                 /* 0.0f NEAR */
        cmd->portal_z_bits = 0x3F800000u;                 /* 1.0f FAR (0x183DB0 multiplies by ZScale -> Z_MAX) */
        cmd->vp[0] = dx; cmd->vp[1] = dy; cmd->vp[2] = lay->w; cmd->vp[3] = lay->h;
        cmd->vp[4] = 0x00000000u;                         /* MinZ = 0.0f (avoid CLIP_MIN==CLIP_MAX XYZRHW clip!) */
        cmd->vp[5] = 0x3F800000u;                         /* MaxZ = 1.0f (CLIP_MAX = ZScale) */
        cmd->rs_cwrite = 0u;
        cmd->rs_zen    = 1u;
        cmd->rs_zfunc  = REFL_CMP_ALWAYS;
        cmd->rs_zwrite = 1u;
        cmd->rs_sen    = 0u;
        cmd->rs_dither = 0u;
        sm->state = REFL_ST_PORTAL_PUSH;
        sm->pushed_lod_mip = 0u;
        return 1u;
    }
    if (ev == REFL_EV_WORLD_BEGIN) {
        if (sm->state != REFL_ST_PORTAL_PUSH || !lay || lay->w < REFL_MIN_W || lay->h < REFL_MIN_H) return 0u;
        if (dx > 3u || dy > 3u || dx + lay->w > lay->pitch_w || dy + lay->h > lay->h_pad) return 0u;
        cmd->vp[0] = dx; cmd->vp[1] = dy; cmd->vp[2] = lay->w; cmd->vp[3] = lay->h;
        cmd->vp[4] = 0x00000000u;                         /* MinZ = 0.0f */
        cmd->vp[5] = 0x3F800000u;                         /* MaxZ = 1.0f */
        cmd->rs_cwrite = REFL_CW_RGB;
        cmd->rs_zen    = 1u;
        cmd->rs_zfunc  = REFL_CMP_LESSEQUAL;
        cmd->rs_zwrite = 1u;
        cmd->rs_sen    = 0u;
        cmd->rs_dither = 1u;
        cmd->push_lod_mip = 1u;
        sm->state = REFL_ST_WORLD_DRAW;
        sm->pushed_lod_mip = 1u;
        return 1u;
    }
    if (ev == REFL_EV_PASS_END) {
        if (sm->state == REFL_ST_IDLE) return 0u;
        cmd->pop_lod_mip = sm->pushed_lod_mip;
        sm->state = REFL_ST_IDLE;
        sm->pushed_lod_mip = 0u;
        return 1u;
    }
    return 0u;
}

/* Safe 3-frame GPU-drain lifecycle check for live refl_own & refl_zfmt pokes:
 *  - Returns 1 iff owned pass may execute this frame with want_zfmt.
 *  - If want_zfmt != active_zfmt while a grant is live, sets reconfig_pending=1 and
 *    returns 0 until retire_left==0 && fence_idle==1 (never reformats in-flight Z_refl!). */
REFL_GR static inline u32 refl_life_can_run(struct refl_life *lf, u32 own, u32 want_zfmt,
                                            u32 has_grant, u32 fence_idle)
{
    if (!lf) return 0u;
    if (!own) {
        if (has_grant) lf->release_pending = 1u;
        return 0u;
    }
    lf->release_pending = 0u;
    if (!has_grant) {
        lf->active_zfmt = want_zfmt;
        lf->reconfig_pending = 0u;
        return 1u;
    }
    if (want_zfmt != lf->active_zfmt) {
        lf->reconfig_pending = 1u;
        if (lf->retire_left == 0u && fence_idle) {
            lf->active_zfmt = want_zfmt;
            lf->reconfig_pending = 0u;
            return 1u;
        }
        return 0u;
    }
    if (lf->reconfig_pending) {
        if (lf->retire_left > 0u || !fence_idle) return 0u;
        lf->reconfig_pending = 0u;
    }
    return 1u;
}

/* Post-Present lifecycle drain tick: returns 1 iff safe to release refl_rt now (0 B). */
REFL_GR static inline u32 refl_life_post_present(struct refl_life *lf, u32 used_this_frame,
                                                 u32 want_release, u32 has_grant, u32 fence_idle)
{
    if (!lf) return 0u;
    if (used_this_frame) {
        lf->retire_left = REFL_RETIRE_FRAMES;
        return 0u;
    }
    if (lf->retire_left > 0u) lf->retire_left--;
    if (want_release && has_grant) lf->release_pending = 1u;
    if (lf->release_pending && has_grant && lf->retire_left == 0u && fence_idle) {
        lf->release_pending = 0u;
        return 1u;
    }
    return 0u;
}

/* Pure integer u32 -> IEEE-754 float32 bits (exact for 0..65535, zero FPU/SSE). */
REFL_GR static inline u32 refl_u32_to_f32_bits(u32 v)
{
    u32 msb, exp, mant;
    if (v == 0u) return 0u;
    msb = 31u;
    while (msb > 0u && !(v & (1u << msb))) msb--;
    exp = 127u + msb;
    if (msb <= 23u) {
        mant = (v << (23u - msb)) & 0x7FFFFFu;
    } else {
        mant = (v >> (msb - 23u)) & 0x7FFFFFu;
    }
    return (exp << 23) | mant;
}

/* Compute NV2A 64-byte-aligned linear texture physical offset for vertical Bayer row shift dy (0..3).
 * Because color_pitch is always a multiple of 64 B, base_va + dy * color_pitch is strictly 64 B aligned
 * and maps composite UV row v -> surface row v + dy with 0.000 px horizontal error. */
REFL_GR static inline u32 refl_tex_bayer_va(u32 base_va, u32 bayer_dy, u32 color_pitch)
{
    return base_va + (bayer_dy & 3u) * color_pitch;
}

/* Copy stock 3-row VS c-84..c-82 mirror composite constants (12 dwords) and replace c-84.zw
 * (dwords 2 & 3) with exact live owned linear RT dimensions (w, h), preserving bump scales & anim. */
REFL_GR static inline void refl_comp_patch_vsc(u32 out[12], const u32 src[12], u32 w, u32 h)
{
    u32 i;
    for (i = 0u; i < 12u; i++) out[i] = src[i];
    out[2] = refl_u32_to_f32_bits(w);
    out[3] = refl_u32_to_f32_bits(h);
}

/* Clip a world-space mirror portal polygon against w_clip >= 0.01f (Sutherland-Hodgman) using
 * row-major clip matrix vsm[4][4] (g_vsm[0..3]), project to screen pixels inside
 * [vp_x..vp_x+vp_w, vp_y..vp_y+vp_h], write up to max_out (x,y) pairs into out_xy, and report
 * tight pixel bounding box. Pure x87 (no-sse,no-mmx), 0 static BSS. Returns clipped vertex count. */
REFL_X87 REFL_X87_FN u32 refl_portal_clip_project(const float *verts_xyz, u32 n_verts,
                                                  const float vsm[4][4],
                                                  u32 vp_x, u32 vp_y, u32 vp_w, u32 vp_h,
                                                  float *out_xy, u32 max_out,
                                                  u32 *out_min_x, u32 *out_min_y,
                                                  u32 *out_max_x, u32 *out_max_y)
{
    float in_c[16][4];
    float cl_c[20][4];
    u32 n_in, n_cl = 0u, i, j;
    const float w_near = 0.01f;
    float fx0 = (float)vp_x, fy0 = (float)vp_y;
    float fw = (float)vp_w, fh = (float)vp_h;
    float fx1 = fx0 + fw, fy1 = fy0 + fh;
    float bmin_x = fx1, bmin_y = fy1, bmax_x = fx0, bmax_y = fy0;

    if (!verts_xyz || n_verts < 3u || !vsm || !vp_w || !vp_h) return 0u;
    n_in = n_verts > 16u ? 16u : n_verts;
    for (i = 0u; i < n_in; i++) {
        float px = verts_xyz[i * 3u + 0u];
        float py = verts_xyz[i * 3u + 1u];
        float pz = verts_xyz[i * 3u + 2u];
        for (j = 0u; j < 4u; j++) {
            in_c[i][j] = vsm[j][0] * px + vsm[j][1] * py + vsm[j][2] * pz + vsm[j][3];
        }
    }

    for (i = 0u; i < n_in; i++) {
        u32 ni = (i + 1u < n_in) ? (i + 1u) : 0u;
        float w0 = in_c[i][3], w1 = in_c[ni][3];
        u32 in0 = (w0 >= w_near) ? 1u : 0u;
        u32 in1 = (w1 >= w_near) ? 1u : 0u;
        if (in0 && n_cl < 20u) {
            for (j = 0u; j < 4u; j++) cl_c[n_cl][j] = in_c[i][j];
            n_cl++;
        }
        if (in0 != in1 && n_cl < 20u) {
            float denom = w1 - w0;
            float t = (denom != 0.0f) ? ((w_near - w0) / denom) : 0.0f;
            if (t < 0.0f) t = 0.0f;
            if (t > 1.0f) t = 1.0f;
            for (j = 0u; j < 4u; j++) cl_c[n_cl][j] = in_c[i][j] + t * (in_c[ni][j] - in_c[i][j]);
            cl_c[n_cl][3] = w_near;
            n_cl++;
        }
    }
    if (n_cl < 3u) return 0u;
    if (max_out && n_cl > max_out) n_cl = max_out;

    for (i = 0u; i < n_cl; i++) {
        float inv_w = 1.0f / cl_c[i][3];
        float sx = fx0 + (0.5f + 0.5f * (cl_c[i][0] * inv_w)) * fw;
        float sy = fy0 + (0.5f - 0.5f * (cl_c[i][1] * inv_w)) * fh;
        if (out_xy) {
            out_xy[i * 2u + 0u] = sx;
            out_xy[i * 2u + 1u] = sy;
        }
        float cx = sx < fx0 ? fx0 : (sx > fx1 ? fx1 : sx);
        float cy = sy < fy0 ? fy0 : (sy > fy1 ? fy1 : sy);
        if (cx < bmin_x) bmin_x = cx;
        if (cx > bmax_x) bmax_x = cx;
        if (cy < bmin_y) bmin_y = cy;
        if (cy > bmax_y) bmax_y = cy;
    }
    if (out_min_x) *out_min_x = (u32)(s32)bmin_x;
    if (out_min_y) *out_min_y = (u32)(s32)bmin_y;
    if (out_max_x) *out_max_x = (u32)(s32)(bmax_x + 0.999f);
    if (out_max_y) *out_max_y = (u32)(s32)(bmax_y + 0.999f);
    return n_cl;
}
/* GPU_REFL_PROD_END */

#ifndef H7_REFL_HOSTTEST

/* Static contract check (#1153/#1360): CONTINUOUS LOW_DMA <64 MiB WC, MEM_FLAG_FENCE_DEFER,
 * 0 B floor -> 512 KiB target -> 1,536 KiB max (fits 4 MiB LOW_DMA without OOM), PQ_GPU_MIRR stage. */
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, REFL_TARGET_BYTES, REFL_MAX_BYTES,
                 0u, REFL_MEM_PRIO | MEM_FLAG_FENCE_DEFER, 0u, PQ_GPU_MIRR);

/* Runtime knobs (#1004: owned planar reflection core default-ON; graceful LOW_DMA degradation
 * falls back to stock quarter RT automatically if granted bytes < REFL_MIN_W x REFL_MIN_H). */
u8 refl_own          = 1u;               /* 0 = stock mirror pass, 1 = owned planar reflection core */
u8 refl_parity_mode  = 0u;               /* 1 = pin logical WxH to live stock quarter (W/2 x H/2 = 640x360 @ 720p) */
u8 refl_zfmt         = REFL_ZFMT_D24S8;  /* 0 = LIN_D24S8 (6 Bpp), 1 = LIN_D16 (4 Bpp) */
u8 refl_mip_bias_q4  = 20u;              /* +1.25f reflection mip LOD bias (Q4: 16..24 = +1.0..+1.5f) */
u8 refl_lod_scale_q4 = 24u;              /* 1.5x model LOD-distance push-down (Q4: 16..32 = 1.0..2.0x) */
u8 refl_bench_det    = 0u;               /* 1 = lock Bayer (dx,dy)=(0,0) for deterministic xbx bench */
u8 refl_portal_mask  = 1u;               /* 1 = Option C zero-stencil depth-push portal mask; 0 = full-vp Z=1.0 */
u8 refl_cull         = 0u;               /* 0 = off until oblique-clipped occ_frame (behind-mirror occluder safety) */
u8 refl_geaa         = 0u;               /* 0 = off by default (RS 0x83 POLY_SMOOTH perturbs transparent alpha) */

/* Live per-frame wiring flags read by ASM hooks (40_gpu_timing.asm / 45_occ_glue.asm). */
u8 refl_active       = 0u;               /* 1 while owned Color_refl holds this frame's reflection */
u8 refl_in_pass      = 0u;               /* 1 while inside render_window mirror pass */
u8 refl_cull_active  = 0u;               /* 1 while occ_active allows CAM_MIRROR culling */
u8 refl_glass_bound  = 0u;               /* 1 after refl_glass_tex_hook bound owned tex for BX==2 glass */

extern u8  g_seam_on;                    /* seam.c: GEAA master switch */
extern s32 g_mir_real_cluster;           /* gpu_timing.c: real camera cluster saved at 0x05DB46 before 0x05DB5F */

/* Scalar / small-struct runtime state (0 static BSS arrays). */
static mem_handle_t          refl_h;
static u32                   refl_va;
static u32                   refl_granted;
static u32                   refl_fence_ent;
static u16                   refl_fence_slot = MEM_REPORT_NONE;
static u8                    refl_seen_frame;
static u8                    refl_hdr_valid;
static u8                    refl_edgeaa_pushed;
static u32                   refl_saved_qsurf;
static u32                   refl_saved_qz;
static struct gsurf          refl_col_surf;
static struct gsurf          refl_col_tex;
static struct gsurf          refl_z_surf;
static struct refl_rt_layout refl_lay;
static struct refl_ctrl      refl_st;
static struct refl_dp_sm     refl_sm;
static struct refl_life      refl_lf;
static struct gpu_ctx        refl_ctx;

#define REFL_FRUSTUM_PX_Y    (*(volatile u32 *)0x002FED6Cu)
#define REFL_GSBSP           (*(volatile const u32 *)0x0039BE58u)
#define REFL_CAM_CLUSTER     (*(volatile const s32 *)0x002FEDC4u)
#define REFL_VIS_CLUSTERS    ((volatile const u32 *)0x002FEDCCu)
#define REFL_Q_SURF_G        (*(volatile u32 *)0x002E35B4u)
#define REFL_Q_DEPTH_G       (*(volatile u32 *)0x002E35B8u)
#define REFL_D3D_BEGIN       ((void (GC_STD *)(u32))0x1846C0u)
#define REFL_D3D_V4F         ((void (GC_STD *)(s32, float, float, float, float))0x184580u)
#define REFL_D3D_END         ((void (GC_STD *)(void))0x184700u)
#define REFL_PRIM_TRIFAN     7u

/* Unbind our static refl_col_tex from any D3D texture stage before freeing/rebuilding backing
 * so D3D8 never holds a dangling texture pointer or decrements a zeroed Common refcount. */
REFL_GR static void refl_unbind_d3d_tex(void)
{
    u32 s;
    for (s = 0u; s < 4u; s++) {
        if (GC_D(0xBA0u + 4u * s) == (u32)&refl_col_tex) {
            GC_SETTEXTURE(s, 0u);
        }
    }
}

/* Build NV2A D3DSurface/D3DTexture headers over current refl_va + refl_lay.
 * NEVER zeros static headers' Common (GS_REF) while D3D might still hold a ref; uses refl_hdr_valid.
 * refl_col_tex shifts base by bayer_dy * color_pitch (exact multiple of 64 B) so composite UV
 * row v reads reflected row v + bayer_dy with zero horizontal shift and zero shader edits. */
REFL_GR static void refl_build_headers(void)
{
    u32 z_code = (refl_lf.active_zfmt == REFL_ZFMT_D16) ? GS_LIN_D16 : GS_LIN_D24S8;
    u32 tex_va, surf_h;
    if (!refl_va || !refl_lay.w || !refl_lay.h || refl_lay.total_bytes > refl_granted) {
        refl_hdr_valid = 0u;
        return;
    }
    surf_h = refl_lay.h + (refl_st.bayer_dy & 3u);
    tex_va = refl_tex_bayer_va(refl_va, refl_st.bayer_dy, refl_lay.color_pitch);
    refl_hdr_valid = (u8)(
        gsurf_hdr(&refl_col_surf, GS_SURFACE, GS_LIN_R5G6B5,
                  refl_va, refl_lay.w, surf_h, refl_lay.color_pitch) &&
        gsurf_hdr(&refl_col_tex,  GS_TEXTURE, GS_LIN_R5G6B5,
                  tex_va, refl_lay.w, refl_lay.h, refl_lay.color_pitch) &&
        gsurf_hdr(&refl_z_surf,   GS_SURFACE, z_code,
                  refl_va + refl_lay.z_offset, refl_lay.w, surf_h, refl_lay.z_pitch));
}

/* IoC rebind callback invoked by src/memory.c on acquire/grow/shrink (safe point only). */
REFL_GR static void refl_on_rebind(void *base, uint32_t granted_bytes, void *ctx)
{
    (void)ctx;
    refl_va = (base && granted_bytes) ? (u32)(uintptr_t)base : 0u;
    refl_granted = refl_va ? granted_bytes : 0u;
    if (!refl_va) {
        memset(&refl_lay, 0, sizeof refl_lay);
    }
    refl_build_headers();
}

static const mem_client_desc_t refl_mem_desc = {
    .contract = {
        .req = { REFL_OWN_ID, REFL_Z_PAGE_ALN, 0u, REFL_TARGET_BYTES, REFL_MAX_BYTES,
                 REFL_MEM_PRIO | MEM_FLAG_FENCE_DEFER,
                 (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_GPU_CONTIG, (u8)MEM_OOM_DEGRADE, 0u },
        .step_bytes = 0u,
        .profile = (u8)MEM_PROFILE_CONTINUOUS,
        .zone = (u8)MEM_ZONE_LOW_DMA,
        .reserved = 0u
    },
    .fixed_hdr_bytes = 0u,
    .elem_bytes      = 1024u,
    .grow_quantum    = REFL_Z_PAGE_ALN,
    .disk_max_bytes  = 0u,
    .on_rebind       = refl_on_rebind,
    .ctx             = 0,
    .client_id       = (u16)REFL_OWN_ID,
    .pf_stage        = (u8)PQ_GPU_MIRR,
    .domain          = MEM_DOM_GPU_RT,
    .base_prio       = (u8)REFL_MEM_PRIO,
    .reserved        = { 0, 0, 0 }
};

/* Poll GPU fence retirement for MEM_FLAG_FENCE_DEFER safety. Returns 1 when idle/retired. */
REFL_GR static u32 refl_fence_idle(void)
{
    if (!refl_fence_ent) return 1u;
    if (!gown_landed(refl_fence_ent)) return 0u;
    refl_fence_ent = 0u;
    if (refl_fence_slot != MEM_REPORT_NONE) {
        (void)mem_report_free(refl_fence_slot);
        refl_fence_slot = MEM_REPORT_NONE;
    }
    return 1u;
}

/* Stamp a non-blocking NV2A timestamp fence at end of reflection use. */
REFL_GR static void refl_fence_stamp(u32 region)
{
    if (refl_fence_slot == MEM_REPORT_NONE) {
        refl_fence_slot = mem_report_alloc(REFL_OWN_ID);
    }
    if (refl_fence_slot != MEM_REPORT_NONE) {
        u32 e = gown_stamp(refl_fence_slot, region);
        if (e) refl_fence_ent = e;
    }
}

/* Release refl_rt back to 0 B once GPU fence has retired (or immediately at GPU-idle mode switch).
 * Always unbinds refl_col_tex from D3D texture stages first and never zeroes static header GS_REF. */
REFL_GR static void refl_release_if_idle(u32 force_idle)
{
    if (!refl_h.id) return;
    if (!force_idle && !refl_fence_idle()) return;
    refl_unbind_d3d_tex();
    if (force_idle && refl_fence_slot != MEM_REPORT_NONE) {
        (void)mem_report_free(refl_fence_slot);
        refl_fence_slot = MEM_REPORT_NONE;
        refl_fence_ent = 0u;
    }
    refl_va = 0u;
    refl_granted = 0u;
    refl_hdr_valid = 0u;
    refl_lf.retire_left = 0u;
    refl_lf.reconfig_pending = 0u;
    refl_lf.release_pending = 0u;
    memset(&refl_lay, 0, sizeof refl_lay);
    mem_release(&refl_h);
}

/* Called from gown_res_begin() (GPU idle) so mode switches never carry stale reflection RTs. */
REFL_GR void refl_res_release(void)
{
    refl_active      = 0u;
    refl_in_pass     = 0u;
    refl_glass_bound = 0u;
    refl_sm.state    = REFL_ST_IDLE;
    refl_release_if_idle(1u);
}

/* Post-Present safe point called from pp_frame_end_c() before mem_frame_tick().
 * Stamps a single post-Present NV2A fence AFTER ALL mirror + composite draws of Frame N have
 * been pushed, and enforces a 3-frame triple-buffer GPU drain + fence retirement before any
 * mem_release() or mem_ack_shrink(). Zero overhead when refl_own == 0 and no grant is held. */
REFL_GR void refl_frame_tick(void)
{
    u8 seen = refl_seen_frame;
    u32 idle_now, want_rel;
    refl_seen_frame  = 0u;
    refl_active      = 0u;
    refl_glass_bound = 0u;
    if (seen) {
        refl_unbind_d3d_tex();
        refl_fence_stamp(GOR_REFL_COMP);
    }
    if (!refl_own && !refl_h.id) return;
    if (!seen) {
        (void)refl_demand_bytes(&refl_st, (u32)(refl_own != 0u), 0u, 0u, 0u, 0u,
                                g_res_cur, refl_lf.active_zfmt, (u32)refl_parity_mode);
    }
    idle_now = refl_fence_idle();
    want_rel = (u32)(refl_st.want_release || !refl_own);
    if (refl_life_post_present(&refl_lf, (u32)seen, want_rel, (u32)(refl_h.id != 0u), idle_now)) {
        (void)mem_need(&refl_h, 0u);
        refl_release_if_idle(0u);
        return;
    }
    if (refl_h.id && mem_pending_shrink(&refl_h) && refl_lf.retire_left == 0u && idle_now) {
        u16 ack_slot = mem_report_alloc(REFL_OWN_ID);
        (void)mem_ack_shrink(&refl_h, ack_slot);
        if (ack_slot != MEM_REPORT_NONE) (void)mem_report_free(ack_slot);
    }
}

/* Acquire/resize refl_rt for this frame's live visible mirror area (vis_w x vis_h).
 * Never passes granted_bytes to mem_need(). Returns 1 if (Color_refl, Z_refl) are ready. */
REFL_GR u32 refl_prepare(u32 has_mirror, u32 vis_w, u32 vis_h, u32 main_w, u32 main_h, u32 dvbl)
{
    u32 need_b, need_kb, idle_now, zf;
    idle_now = refl_fence_idle();
    if (!refl_life_can_run(&refl_lf, (u32)refl_own, (u32)refl_zfmt, (u32)(refl_h.id != 0u), idle_now)) {
        return 0u;
    }
    zf = refl_lf.active_zfmt;
    need_b = refl_demand_bytes(&refl_st, has_mirror, vis_w, vis_h,
                               main_w, main_h, g_res_cur, zf, (u32)refl_parity_mode);
    if (need_b == 0u) {
        if (refl_h.id && refl_lf.retire_left == 0u && idle_now) {
            (void)mem_need(&refl_h, 0u);
            if (refl_st.want_release) refl_release_if_idle(0u);
        }
        return 0u;
    }
    if (!refl_h.id) {
        if (mem_bind_client(&refl_h, &refl_mem_desc) > (u32)MEM_ST_DEGRADED || !refl_va) return 0u;
    }
    if (need_b > REFL_MAX_BYTES) need_b = REFL_MAX_BYTES;
    need_kb = (need_b + 1023u) >> 10;
    if (mem_need(&refl_h, need_kb) > (u32)MEM_ST_DEGRADED) {
        if (!refl_va || !refl_granted) return 0u;
    }
    if (!refl_va || !refl_granted) return 0u;
    if (!refl_calc_rt_size(refl_granted, main_w, main_h, g_res_cur,
                           zf, (u32)refl_parity_mode, &refl_lay)) {
        return 0u;
    }
    refl_bayer_step(&refl_st, g_res_cur, dvbl, (u32)refl_bench_det);
    refl_build_headers();
    return (u32)refl_hdr_valid;
}

/* Reflection mip LOD bias push-down (+1.0f..+1.5f + 1X trilinear, #1449 TFL_DIRTY pattern)
 * and model LOD-distance push-down via render_frustum_px_y (0x002FED6C). */
REFL_GR static void refl_lod_mip_push(void)
{
    if (!refl_st.mip_pushed) {
        refl_st.saved_tfl_eff     = g_tfl_eff;
        refl_st.saved_dev_lodbias = TFL_DEV_LODBIAS;
        g_tfl_eff                 = 0u;
        TFL_DEV_LODBIAS           = refl_mip_bias_bits((u32)refl_mip_bias_q4);
        TFL_DIRTY                |= 0x10u;
        refl_st.mip_pushed        = 1u;
    }
    if (!refl_st.lod_pushed) {
        u32 orig = REFL_FRUSTUM_PX_Y;
        refl_st.saved_frustum_px_y = orig;
        REFL_FRUSTUM_PX_Y          = refl_scale_px_y_bits(orig, (u32)refl_lod_scale_q4);
        refl_st.lod_pushed         = 1u;
    }
}

REFL_GR static void refl_lod_mip_pop(void)
{
    if (refl_st.lod_pushed) {
        REFL_FRUSTUM_PX_Y  = refl_st.saved_frustum_px_y;
        refl_st.lod_pushed = 0u;
    }
    if (refl_st.mip_pushed) {
        TFL_DEV_LODBIAS    = refl_st.saved_dev_lodbias;
        g_tfl_eff          = refl_st.saved_tfl_eff;
        TFL_DIRTY         |= 0x10u;
        refl_st.mip_pushed = 0u;
    }
}

/* Option C Stage 1: begin GOR_REFL, bind (Color_refl, Z_refl), clear Z_refl=0.0f NEAR (zero stencil),
 * and arm portal depth-push state (ColorWrite=0, ZFunc=ALWAYS, ZWrite=1, MinZ=MaxZ=1.0f). */
REFL_GR u32 refl_portal_mask_begin(u32 clear_color_too)
{
    struct refl_dp_cmd cmd;
    if (!refl_col_surf.common || !refl_z_surf.common) return 0u;
    if (!refl_dp_step(&refl_sm, REFL_EV_PORTAL_BEGIN, &refl_lay,
                      refl_st.bayer_dx, refl_st.bayer_dy, clear_color_too, &cmd)) {
        return 0u;
    }
    gown_begin(GOR_REFL);
    gpu_ctx_save(&refl_ctx);
    GC_SETRT((u32)&refl_col_surf, (u32)&refl_z_surf);
    GC_SETVIEWPORT(cmd.vp);
    GO_CLEAR(0u, 0, cmd.clear_mask, 0u, cmd.clear_z_bits, 0u);
    GC_SETRS(TF_RS_CULL, 0u); /* D3DCULL_NONE: never back-face cull double-sided mirror portals (c40 doors) */
    GC_SETRS(TF_RS_SEN, 0u);
    GC_SETRS(TF_RS_CWRITE, cmd.rs_cwrite);
    GC_SETRS(TF_RS_ZEN, cmd.rs_zen);
    GC_SETRS(TF_RS_ZFUNC, cmd.rs_zfunc);
    GC_SETRS(TF_RS_ZWRITE, cmd.rs_zwrite);
    GC_SETRS(REFL_RS_DITHER, cmd.rs_dither);
    return 1u;
}

/* Option C Stage 2: restore viewport MinZ=0.0f MaxZ=1.0f, arm Early-Z LESSEQUAL + RGB + 4x4 Bayer
 * dithering, and apply reflection mip/model LOD push-down for reflected world draws. */
REFL_GR u32 refl_world_draw_begin(void)
{
    struct refl_dp_cmd cmd;
    if (!refl_dp_step(&refl_sm, REFL_EV_WORLD_BEGIN, &refl_lay,
                      refl_st.bayer_dx, refl_st.bayer_dy, 0u, &cmd)) {
        return 0u;
    }
    GC_SETVIEWPORT(cmd.vp);
    GC_SETRS(TF_RS_CULL, refl_ctx.rs[TF_RS_CULL]);
    GC_SETRS(TF_RS_SEN, 0u);
    GC_SETRS(TF_RS_CWRITE, cmd.rs_cwrite);
    GC_SETRS(TF_RS_ZEN, cmd.rs_zen);
    GC_SETRS(TF_RS_ZFUNC, cmd.rs_zfunc);
    GC_SETRS(TF_RS_ZWRITE, cmd.rs_zwrite);
    GC_SETRS(REFL_RS_DITHER, cmd.rs_dither);
    if (cmd.push_lod_mip) refl_lod_mip_push();
    return 1u;
}

/* Option C Stage 3: restore LOD/mip state, stamp NV2A fence, restore D3D context & close GOR_REFL. */
REFL_GR void refl_pass_end(void)
{
    struct refl_dp_cmd cmd;
    if (!refl_dp_step(&refl_sm, REFL_EV_PASS_END, &refl_lay, 0u, 0u, 0u, &cmd)) return;
    if (cmd.pop_lod_mip) refl_lod_mip_pop();
    refl_fence_stamp(GOR_REFL);
    gpu_ctx_restore(&refl_ctx);
    gown_end(GOR_REFL, GO_SURF | GO_DEFER | GO_RS | GO_TEX | GO_KEEPRT);
}

/* Owned composite framing (GOR_REFL_COMP): binds owned LIN_R5G6B5 reflection texture on Stage 3,
 * enforces intact main_Z Early-Z (LESSEQUAL, ZWrite=0, zero stencil), and stamps fence on end. */
REFL_GR u32 refl_comp_begin(const u32 vsc_c84_3rows[12])
{
    if (!refl_own || !refl_col_tex.common) return 0u;
    gown_begin(GOR_REFL_COMP);
    GC_SETRS(TF_RS_SEN, 0u);
    GC_SETRS(TF_RS_ZEN, 1u);
    GC_SETRS(TF_RS_ZFUNC, REFL_CMP_LESSEQUAL);
    GC_SETRS(TF_RS_ZWRITE, 0u);
    GC_SETTEXTURE(3u, (u32)&refl_col_tex);
    if (vsc_c84_3rows) {
        gpu_vsc_set(-84, vsc_c84_3rows, 3u);
    }
    return 1u;
}

REFL_GR void refl_comp_end(void)
{
    refl_fence_stamp(GOR_REFL_COMP);
    gown_end(GOR_REFL_COMP, GO_DEFER | GO_RS | GO_TEX | GO_KEEPRT);
}

/* ---- #1004 Slice 4 Live Pipeline Hooks (gated on refl_own=0|1; stock untouched when 0) ---- */

/* Read logical front-buffer dimensions (excludes MSAA expansion; fallback 1280x720). */
REFL_GR static void refl_main_fb_dims(u32 *out_w, u32 *out_h)
{
    u32 sz = *(volatile const u32 *)(GC_DEV + 0x2168u + 0x10u);
    if (sz) {
        *out_w = (sz & 0xFFFu) + 1u;
        *out_h = ((sz >> 12) & 0xFFFu) + 1u;
    } else {
        *out_w = 1280u;
        *out_h = 720u;
    }
}

/* Project mirror polygons from ALL visible BSP clusters (g_render_visible_clusters 0x2FEDCC
 * + REFL_CAM_CLUSTER PVS row g_sbsp+0x14C, matching render_mirror_find 0x052F50) via g_vsm[0..3]
 * and emit Option C depth-push triangle fans (v.z=1.0f -> 0x183DB0 * ZScale = exact Z_MAX FAR)
 * with +/-2 px conservative screen-space expansion so oblique edges never drop pixels. */
REFL_X87 static u32 refl_emit_portal_quads(u32 vp_x, u32 vp_y, u32 vp_w, u32 vp_h)
{
    u32 sbsp = REFL_GSBSP;
    s32 cam_cl = (g_mir_real_cluster >= 0) ? g_mir_real_cluster : REFL_CAM_CLUSTER;
    u32 drawn = 0u;
    float vsm_f[4][4];
    float xy[40];
    float fx0 = (float)vp_x, fy0 = (float)vp_y;
    float fx1 = fx0 + (float)vp_w, fy1 = fy0 + (float)vp_h;

    __builtin_memcpy(vsm_f, g_vsm, sizeof vsm_f);
    if (sbsp) {
        s32 cl_cnt = *(volatile const s32 *)(sbsp + 0x134u);
        u32 cl_ptr = *(volatile const u32 *)(sbsp + 0x138u);
        u32 pvs_base = *(volatile const u32 *)(sbsp + 0x14Cu);
        u32 pvs_words = (cl_cnt > 0) ? (((u32)cl_cnt + 31u) >> 5) : 0u;
        const volatile u32 *pvs_row = (pvs_base && cam_cl >= 0 && cam_cl < cl_cnt && pvs_words)
            ? (const volatile u32 *)(pvs_base + (u32)cam_cl * pvs_words * 4u)
            : 0;
        if (cl_ptr && cl_cnt > 0) {
            u32 cl;
            if (cl_cnt > 256) cl_cnt = 256;
            for (cl = 0u; cl < (u32)cl_cnt; cl++) {
                u32 w_idx = cl >> 5, bit = 1u << (cl & 31u);
                u32 vis = (u32)(cam_cl < 0) |
                          (u32)((s32)cl == cam_cl) |
                          ((REFL_VIS_CLUSTERS[w_idx] & bit) != 0u) |
                          (pvs_row && (pvs_row[w_idx] & bit) != 0u);
                u32 cbase, m_ptr, i;
                s32 m_cnt;
                if (!vis) continue;
                cbase = cl_ptr + cl * 0x68u;
                m_cnt = *(volatile const s32 *)(cbase + 0x50u);
                m_ptr = *(volatile const u32 *)(cbase + 0x54u);
                if (!m_ptr || m_cnt <= 0) continue;
                if (m_cnt > 16) m_cnt = 16;
                for (i = 0u; i < (u32)m_cnt; i++) {
                    u32 mbase = m_ptr + i * 0x40u;
                    u32 nv = (u32)*(volatile const u16 *)(mbase + 0x34u);
                    const float *vp = (const float *)(uintptr_t)*(volatile const u32 *)(mbase + 0x38u);
                    u32 n_out = refl_portal_clip_project(vp, nv, vsm_f, vp_x, vp_y, vp_w, vp_h,
                                                         xy, 20u, 0, 0, 0, 0);
                    if (n_out >= 3u) {
                        float cx = 0.0f, cy = 0.0f, inv_n = 1.0f / (float)n_out;
                        u32 k;
                        for (k = 0u; k < n_out; k++) {
                            cx += xy[k * 2u + 0u];
                            cy += xy[k * 2u + 1u];
                        }
                        cx *= inv_n; cy *= inv_n;
                        REFL_D3D_BEGIN(REFL_PRIM_TRIFAN);
                        for (k = 0u; k < n_out; k++) {
                            float sx = xy[k * 2u + 0u], sy = xy[k * 2u + 1u];
                            sx += (sx < cx) ? -2.0f : 2.0f;
                            sy += (sy < cy) ? -2.0f : 2.0f;
                            if (sx < fx0) sx = fx0; else if (sx > fx1) sx = fx1;
                            if (sy < fy0) sy = fy0; else if (sy > fy1) sy = fy1;
                            REFL_D3D_V4F(-1, sx, sy, 1.0f, 1.0f);
                        }
                        REFL_D3D_END();
                        drawn++;
                    }
                }
            }
        }
    }
    if (drawn == 0u) {
        /* Fail-open full-viewport fallback (e.g. standing directly on mirror plane): write Z=1.0 FAR. */
        REFL_D3D_BEGIN(REFL_PRIM_TRIFAN);
        REFL_D3D_V4F(-1, fx0, fy0, 1.0f, 1.0f);
        REFL_D3D_V4F(-1, fx1, fy0, 1.0f, 1.0f);
        REFL_D3D_V4F(-1, fx1, fy1, 1.0f, 1.0f);
        REFL_D3D_V4F(-1, fx0, fy1, 1.0f, 1.0f);
        REFL_D3D_END();
        drawn = 1u;
    }
    return drawn;
}

/* Estimate visible mirror screen area before render_window across all visible/PVS clusters
 * using main-window g_vsm_win[0..3]. Falls back to main_w/2 x main_h/2. Pure x87 (no-sse,no-mmx). */
REFL_X87 static void refl_estimate_vis_wh(u32 main_w, u32 main_h, u32 *out_w, u32 *out_h)
{
    u32 sbsp = REFL_GSBSP;
    s32 cam_cl = (g_mir_real_cluster >= 0) ? g_mir_real_cluster : REFL_CAM_CLUSTER;
    u32 min_x = main_w, min_y = main_h, max_x = 0u, max_y = 0u;
    u32 any = 0u;
    float vsm_f[4][4];

    *out_w = main_w >> 1;
    *out_h = main_h >> 1;
    if (!sbsp) return;
    __builtin_memcpy(vsm_f, g_vsm_win, sizeof vsm_f);
    {
        s32 cl_cnt = *(volatile const s32 *)(sbsp + 0x134u);
        u32 cl_ptr = *(volatile const u32 *)(sbsp + 0x138u);
        u32 pvs_base = *(volatile const u32 *)(sbsp + 0x14Cu);
        u32 pvs_words = (cl_cnt > 0) ? (((u32)cl_cnt + 31u) >> 5) : 0u;
        const volatile u32 *pvs_row = (pvs_base && cam_cl >= 0 && cam_cl < cl_cnt && pvs_words)
            ? (const volatile u32 *)(pvs_base + (u32)cam_cl * pvs_words * 4u)
            : 0;
        if (cl_ptr && cl_cnt > 0) {
            u32 cl;
            if (cl_cnt > 256) cl_cnt = 256;
            for (cl = 0u; cl < (u32)cl_cnt; cl++) {
                u32 w_idx = cl >> 5, bit = 1u << (cl & 31u);
                u32 vis = (u32)(cam_cl < 0) |
                          (u32)((s32)cl == cam_cl) |
                          ((REFL_VIS_CLUSTERS[w_idx] & bit) != 0u) |
                          (pvs_row && (pvs_row[w_idx] & bit) != 0u);
                u32 cbase, m_ptr, i;
                s32 m_cnt;
                if (!vis) continue;
                cbase = cl_ptr + cl * 0x68u;
                m_cnt = *(volatile const s32 *)(cbase + 0x50u);
                m_ptr = *(volatile const u32 *)(cbase + 0x54u);
                if (!m_ptr || m_cnt <= 0) continue;
                if (m_cnt > 16) m_cnt = 16;
                for (i = 0u; i < (u32)m_cnt; i++) {
                    u32 mbase = m_ptr + i * 0x40u;
                    u32 nv = (u32)*(volatile const u16 *)(mbase + 0x34u);
                    const float *vp = (const float *)(uintptr_t)*(volatile const u32 *)(mbase + 0x38u);
                    u32 x0 = 0u, y0 = 0u, x1 = 0u, y1 = 0u;
                    if (refl_portal_clip_project(vp, nv, vsm_f, 0u, 0u, main_w, main_h,
                                                 0, 0u, &x0, &y0, &x1, &y1) >= 3u) {
                        if (x0 < min_x) min_x = x0;
                        if (y0 < min_y) min_y = y0;
                        if (x1 > max_x) max_x = x1;
                        if (y1 > max_y) max_y = y1;
                        any = 1u;
                    }
                }
            }
        }
    }
    if (any && max_x > min_x && max_y > min_y) {
        *out_w = max_x - min_x;
        *out_h = max_y - min_y;
    }
}

/* Entry of mirror render_window (0x05DB75 refl_mir_win_hook) when refl_own == 1.
 * Allocates/resizes owned refl_rt and swaps Halo's quarter RT/depth globals so 0x0800E0 -> 0x07E8A0
 * binds (&refl_col_surf, &refl_z_surf) natively. */
REFL_X87 void refl_mir_begin_c(const void *render_frustum)
{
    u32 main_w, main_h, vis_w, vis_h, dvbl;
    (void)render_frustum;
    refl_in_pass = 0u;
    refl_cull_active = 0u;
    if (!refl_own) return;

    refl_main_fb_dims(&main_w, &main_h);
    if (refl_parity_mode) {
        vis_w = main_w >> 1;
        vis_h = main_h >> 1;
    } else {
        vis_w = main_w >> 1;
        vis_h = main_h >> 1;
        refl_estimate_vis_wh(main_w, main_h, &vis_w, &vis_h);
    }
    dvbl = (g_res_cur == 7u) ? (u32)(g_f540_lock60 > 0u) : 1u;
    if (!refl_prepare(1u, vis_w, vis_h, main_w, main_h, dvbl)) {
        return; /* fail-open to stock quarter RT on OOM / zfmt drain */
    }

    refl_saved_qsurf = REFL_Q_SURF_G;
    refl_saved_qz    = REFL_Q_DEPTH_G;
    REFL_Q_SURF_G    = (u32)&refl_col_surf;
    REFL_Q_DEPTH_G   = (u32)&refl_z_surf;
    refl_in_pass     = 1u;
    refl_active      = 1u;
    refl_seen_frame  = 1u;
    refl_cull_active = 0u; /* never run unclipped occ_frame on mirrored camera (behind-mirror occluders) */
}

/* Called at gm_sky right after 0x0800E0 bound (&refl_col_surf, &refl_z_surf) and uploaded Lengyel
 * oblique g_vsm[0..3], strictly before reflected render_sky / objects / BSP1.
 * When refl_portal_mask != 0, runs Option C zero-stencil depth-push portal mask inside GOR_REFL
 * (Z_refl cleared to 0.0f NEAR, multi-cluster mirror polygons written at v.z=1.0f FAR via
 * D3D_LoadPassthroughProgram * ZScale with MinZ=0.0f MaxZ=1.0f so zero Z-clip risk), then sets
 * world viewport (0, bayer_dy, w, h, 0..1), DITHER=1, mip LOD bias & 0x002FED6C model LOD push-down. */
REFL_X87 void refl_on_mirror_wb_done(void)
{
    struct refl_dp_cmd cmd;
    u32 vp_dy;
    if (!refl_in_pass || !refl_hdr_valid) return;

    vp_dy = refl_st.bayer_dy & 3u;
    if (!refl_dp_step(&refl_sm, REFL_EV_PORTAL_BEGIN, &refl_lay, 0u, vp_dy, 1u, &cmd)) return;

    gown_begin(GOR_REFL);
    if (refl_portal_mask) {
        gpu_ctx_save(&refl_ctx);
        GC_SETRT((u32)&refl_col_surf, (u32)&refl_z_surf);
        GC_SETVIEWPORT(cmd.vp);
        GO_CLEAR(0u, 0, cmd.clear_mask, 0u, cmd.clear_z_bits, 0u);
        GC_SETRS(TF_RS_SEN, 0u);
        GC_SETRS(TF_RS_CULL, 0u);
        GC_SETRS(TF_RS_ABLEND, 0u);
        GC_SETRS(TF_RS_ATEST, 0u);
        GC_SETRS(TF_RS_CWRITE, cmd.rs_cwrite);
        GC_SETRS(TF_RS_ZEN, cmd.rs_zen);
        GC_SETRS(TF_RS_ZFUNC, cmd.rs_zfunc);
        GC_SETRS(TF_RS_ZWRITE, cmd.rs_zwrite);
        GC_SETRS(REFL_RS_DITHER, 0u);
        GC_SETPS(0u);
        GC_SETVS(0x004u);
        (void)refl_emit_portal_quads(0u, vp_dy, refl_lay.w, refl_lay.h);
        gpu_ctx_restore(&refl_ctx);
    } else {
        /* A/B diagnostic mode (refl_portal_mask == 0): clear full Z_refl to 1.0f FAR (zero stencil). */
        GC_SETVIEWPORT(cmd.vp);
        GO_CLEAR(0u, 0, 0xF1u, 0u, 0x3F800000u, 0u);
    }

    if (refl_dp_step(&refl_sm, REFL_EV_WORLD_BEGIN, &refl_lay, 0u, vp_dy, 0u, &cmd)) {
        GC_SETVIEWPORT(cmd.vp);
        GC_SETRS(TF_RS_SEN, 0u);
        GC_SETRS(REFL_RS_DITHER, cmd.rs_dither);
        if (g_seam_on && refl_geaa) {
            GC_SETRS(REFL_RS_EDGEAA, 1u);
            refl_edgeaa_pushed = 1u;
        }
        if (cmd.push_lod_mip) refl_lod_mip_push();
    }
    /* Close GOR_REFL without GO_SURF so the (0, bayer_dy, w, h, 0..1) viewport stays live
     * across Halo's reflected draws and gown_cur == 0 (zero GOK_NEST). */
    gown_end(GOR_REFL, GO_DEFER | GO_RS | GO_VS | GO_PS);
}

/* Epilogue of mirror render_window (0x05DB75 refl_mir_win_hook): restores LOD/mip/edge-AA
 * and stock quarter globals cleanly even if refl_own was poked mid-pass. */
REFL_X87 void refl_mir_end_c(void)
{
    struct refl_dp_cmd cmd;
    if (!refl_in_pass) return;

    if (refl_dp_step(&refl_sm, REFL_EV_PASS_END, &refl_lay, 0u, 0u, 0u, &cmd)) {
        if (cmd.pop_lod_mip) refl_lod_mip_pop();
    } else {
        refl_lod_mip_pop();
    }
    /* c40_battle flicker: owned region so the world DITHER / EDGEAA writes below are re-armed for D3D's next flush
     * (no shadow leak into Halo's post-mirror draws). VS is already fully restored by gpu_ctx_restore() step 6. */
    gown_begin(GOR_REFL);
    GC_SETRS(REFL_RS_DITHER, 0u);
    if (refl_edgeaa_pushed) {
        GC_SETRS(REFL_RS_EDGEAA, 0u);
        refl_edgeaa_pushed = 0u;
    }
    gown_end(GOR_REFL, GO_DEFER | GO_RS);
    refl_cull_active = 0u;
    REFL_Q_SURF_G = refl_saved_qsurf;
    REFL_Q_DEPTH_G = refl_saved_qz;
    refl_in_pass = 0u;
}

/* Composite texture bind hook (0x0763B0 BSP mirror & 0x0686D0 glass BX==2 mirror):
 * binds owned LIN_R5G6B5 refl_col_tex (already shifted by bayer_dy * color_pitch) on stage
 * inside GOR_REFL_COMP, preserving stock PSTextureModes=0x8C61 & main_Z early-Z.
 * Fence is stamped post-Present in refl_frame_tick() strictly AFTER the composite draw! */
REFL_GR void refl_comp_bind_tex_c(u32 stage, u32 is_glass)
{
    if (!refl_active || !refl_hdr_valid) return;
    gown_begin(GOR_REFL_COMP);
    GC_SETRS(TF_RS_SEN, 0u);
    GC_SETTEXTURE(stage & 3u, (u32)&refl_col_tex);
    if (is_glass) refl_glass_bound = 1u;
    gown_end(GOR_REFL_COMP, GO_DEFER | GO_RS | GO_TEX);
}

/* Composite VS c-84 upload hook (0x07656D BSP mirror & 0x0688B2 glass BX==2 mirror):
 * replaces stock 320/240 (or W/2 x H/2) linear-texel dims in c-84.zw with live owned (w, h)
 * and uploads via shadow-safe gpu_vsc_set(). Pure integer (general-regs-only, zero XMM). */
REFL_GR void refl_comp_vsc_c(s32 reg, const u32 *data, u32 count, u32 is_glass)
{
    u32 tmp[12];
    if (is_glass) refl_glass_bound = 0u;
    if (refl_active && data && count == 3u && reg == -84 && refl_lay.w && refl_lay.h) {
        refl_comp_patch_vsc(tmp, data, refl_lay.w, refl_lay.h);
        gpu_vsc_set(reg, tmp, count);
        return;
    }
    gpu_vsc_set(reg, data, count);
}

#endif /* !H7_REFL_HOSTTEST */
