/* gpu_refl.c - #1004 Slice 3: Owned Planar Reflection Core (module: gpu; #included by gpu_rs.c
 * in the occ.c unity build in every flavour).
 *
 * Design:
 *  - Continuous LOW_DMA (<64 MiB WC) memory contract `refl_rt` (MEM_PROFILE_CONTINUOUS,
 *    MEM_FLAG_FENCE_DEFER, 0 B floor -> 256 KiB target -> 5,632 KiB max; priority 96 below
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
#define REFL_TARGET_BYTES        (256u << 10)   /* 256 KiB target grant */
#define REFL_MAX_BYTES           (5632u << 10)  /* 5,632 KiB max (covers 1280x720+4 @ 6 Bpp = 5,568 KiB) */
#define REFL_IDLE_RELEASE_FRAMES 60u            /* release to 0 B after 60 frames with 0 visible mirrors */

#define REFL_MEM_PRIO            96u   /* elastic priority below fb_pool and culler clients */
#define REFL_OWN_ID              0x6101u

/* Halo D3D8 render-state constants (RS[65] = 0x40310 NV097_SET_DITHER_ENABLE verified at 0x1F08C8). */
#define REFL_RS_DITHER           65u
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

    /* Parity A/B lock: exact stock quarter W/2 x H/2 (e.g. 640x360 @ 720p, 320x240 @ 480p). */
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
    st->bayer_dx = st->bayer_phase & 3u;
    st->bayer_dy = (st->bayer_phase >> 2) & 3u;
    st->bayer_phase = (st->bayer_phase + 1u) & 15u;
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
 *   IDLE -> PORTAL_PUSH (Z_refl clear 0.0f NEAR, ColorWrite=0, ZFunc=ALWAYS, ZWrite=1, MinZ=MaxZ=1.0f)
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
    cmd->clear_mask = 0u; cmd->clear_z_bits = 0u;
    for (i = 0u; i < 6u; i++) cmd->vp[i] = 0u;
    cmd->rs_cwrite = 0u; cmd->rs_zen = 0u; cmd->rs_zfunc = 0u;
    cmd->rs_zwrite = 0u; cmd->rs_sen = 0u; cmd->rs_dither = 0u;
    cmd->push_lod_mip = 0u; cmd->pop_lod_mip = 0u;

    if (ev == REFL_EV_PORTAL_BEGIN) {
        if (sm->state != REFL_ST_IDLE || !lay || lay->w < REFL_MIN_W || lay->h < REFL_MIN_H) return 0u;
        if (dx > 3u || dy > 3u || dx + lay->w > lay->pitch_w || dy + lay->h > lay->h_pad) return 0u;
        cmd->clear_mask   = clear_color ? 0xF1u : 0x01u; /* Z only or ARGB+Z; bit 0x02 stencil ALWAYS 0 */
        cmd->clear_z_bits = 0x00000000u;                 /* 0.0f NEAR */
        cmd->vp[0] = dx; cmd->vp[1] = dy; cmd->vp[2] = lay->w; cmd->vp[3] = lay->h;
        cmd->vp[4] = 0x3F800000u;                        /* MinZ = 1.0f */
        cmd->vp[5] = 0x3F800000u;                        /* MaxZ = 1.0f */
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
        cmd->vp[4] = 0x00000000u;                        /* MinZ = 0.0f */
        cmd->vp[5] = 0x3F800000u;                        /* MaxZ = 1.0f */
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
/* GPU_REFL_PROD_END */

#ifndef H7_REFL_HOSTTEST

/* Static contract check (#1153/#1360): CONTINUOUS LOW_DMA <64 MiB WC, MEM_FLAG_FENCE_DEFER,
 * 0 B floor -> 256 KiB target -> 5,632 KiB max, PQ_GPU_MIRR profiler stage. */
MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 0u, REFL_TARGET_BYTES, REFL_MAX_BYTES,
                 0u, REFL_MEM_PRIO | MEM_FLAG_FENCE_DEFER, 0u, PQ_GPU_MIRR);

/* Runtime knobs (zero stock deletion in Slice 3; default refl_own=0 keeps stock path active
 * until Slice 4 parity A/B benching proves win at identical R5G6B5 + WxH). */
u8 refl_own          = 0u;               /* 0 = stock mirror pass, 1 = owned planar reflection core */
u8 refl_parity_mode  = 0u;               /* 1 = pin logical WxH to stock quarter (W/2 x H/2) for A/B */
u8 refl_zfmt         = REFL_ZFMT_D24S8;  /* 0 = LIN_D24S8 (6 Bpp), 1 = LIN_D16 (4 Bpp) */
u8 refl_mip_bias_q4  = 20u;              /* +1.25f reflection mip LOD bias (Q4: 16..24 = +1.0..+1.5f) */
u8 refl_lod_scale_q4 = 24u;              /* 1.5x model LOD-distance push-down (Q4: 16..32 = 1.0..2.0x) */
u8 refl_bench_det    = 0u;               /* 1 = lock Bayer (dx,dy)=(0,0) for deterministic xbx bench */

/* Scalar / small-struct runtime state (0 static BSS arrays). */
static mem_handle_t          refl_h;
static u32                   refl_va;
static u32                   refl_granted;
static u32                   refl_fence_ent;
static u16                   refl_fence_slot = MEM_REPORT_NONE;
static struct gsurf          refl_col_surf;
static struct gsurf          refl_col_tex;
static struct gsurf          refl_z_surf;
static struct refl_rt_layout refl_lay;
static struct refl_ctrl      refl_st;
static struct refl_dp_sm     refl_sm;
static struct gpu_ctx        refl_ctx;

#define REFL_FRUSTUM_PX_Y    (*(volatile u32 *)0x002FED6Cu)

/* Build NV2A D3DSurface/D3DTexture headers over current refl_va + refl_lay. */
REFL_GR static void refl_build_headers(void)
{
    u32 z_code = (refl_zfmt == REFL_ZFMT_D16) ? GS_LIN_D16 : GS_LIN_D24S8;
    if (!refl_va || !refl_lay.w || !refl_lay.h || refl_lay.total_bytes > refl_granted) {
        memset(&refl_col_surf, 0, sizeof refl_col_surf);
        memset(&refl_col_tex,  0, sizeof refl_col_tex);
        memset(&refl_z_surf,   0, sizeof refl_z_surf);
        return;
    }
    (void)gsurf_hdr(&refl_col_surf, GS_SURFACE, GS_LIN_R5G6B5,
                    refl_va, refl_lay.pitch_w, refl_lay.h_pad, refl_lay.color_pitch);
    (void)gsurf_hdr(&refl_col_tex,  GS_TEXTURE, GS_LIN_R5G6B5,
                    refl_va, refl_lay.pitch_w, refl_lay.h_pad, refl_lay.color_pitch);
    (void)gsurf_hdr(&refl_z_surf,   GS_SURFACE, z_code,
                    refl_va + refl_lay.z_offset, refl_lay.pitch_w, refl_lay.h_pad, refl_lay.z_pitch);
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

/* Release refl_rt back to 0 B once GPU fence has retired (or immediately at GPU-idle mode switch). */
REFL_GR static void refl_release_if_idle(u32 force_idle)
{
    if (!refl_h.id) return;
    if (!force_idle && !refl_fence_idle()) return;
    if (force_idle && refl_fence_slot != MEM_REPORT_NONE) {
        (void)mem_report_free(refl_fence_slot);
        refl_fence_slot = MEM_REPORT_NONE;
        refl_fence_ent = 0u;
    }
    refl_va = 0u;
    refl_granted = 0u;
    memset(&refl_lay, 0, sizeof refl_lay);
    refl_build_headers();
    mem_release(&refl_h);
}

/* Called from gown_res_begin() (GPU idle) so mode switches never carry stale reflection RTs. */
REFL_GR void refl_res_release(void)
{
    refl_release_if_idle(1u);
}

/* Post-Present safe point called from pp_frame_end_c() before mem_frame_tick().
 * Zero overhead when refl_own == 0 and no grant is held. */
REFL_GR void refl_frame_tick(void)
{
    if (!refl_own && !refl_h.id) return;
    if (refl_h.id) {
        if (mem_pending_shrink(&refl_h) && refl_fence_idle()) {
            u16 ack_slot = mem_report_alloc(REFL_OWN_ID);
            (void)mem_ack_shrink(&refl_h, ack_slot);
            if (ack_slot != MEM_REPORT_NONE) (void)mem_report_free(ack_slot);
        }
        if (refl_st.want_release) {
            (void)mem_need(&refl_h, 0u);
            refl_release_if_idle(0u);
        }
    }
}

/* Acquire/resize refl_rt for this frame's live visible mirror area (vis_w x vis_h).
 * Never passes granted_bytes to mem_need(). Returns 1 if (Color_refl, Z_refl) are ready. */
REFL_GR u32 refl_prepare(u32 has_mirror, u32 vis_w, u32 vis_h, u32 main_w, u32 main_h, u32 dvbl)
{
    u32 need_b, need_kb;
    if (!refl_own) return 0u;
    need_b = refl_demand_bytes(&refl_st, has_mirror, vis_w, vis_h,
                               main_w, main_h, g_res_cur, (u32)refl_zfmt, (u32)refl_parity_mode);
    if (need_b == 0u) {
        if (refl_h.id) {
            (void)mem_need(&refl_h, 0u);
            if (refl_st.want_release) refl_release_if_idle(0u);
        }
        return 0u;
    }
    if (!refl_h.id) {
        if (mem_bind_client(&refl_h, &refl_mem_desc) > (u32)MEM_ST_DEGRADED || !refl_va) return 0u;
    }
    need_kb = (need_b + 1023u) >> 10;
    if (refl_fence_idle()) {
        (void)mem_need(&refl_h, need_kb);
    }
    if (!refl_va || !refl_granted) return 0u;
    if (!refl_calc_rt_size(refl_granted, main_w, main_h, g_res_cur,
                           (u32)refl_zfmt, (u32)refl_parity_mode, &refl_lay)) {
        return 0u;
    }
    refl_build_headers();
    refl_bayer_step(&refl_st, g_res_cur, dvbl, (u32)refl_bench_det);
    return (refl_col_surf.common != 0u && refl_z_surf.common != 0u) ? 1u : 0u;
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

#endif /* !H7_REFL_HOSTTEST */
