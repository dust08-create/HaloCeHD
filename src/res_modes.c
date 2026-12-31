/* res_modes.c - resolution mode tables, site patching, request & AA-copy
 * scaling (gpu module; #included by occ.c after res_switch.c).
 *
 * Wave 2 (#55): src/asm/30_res_modes.asm is retired; C owns all mode tables,
 * present parameters, viewports, UI scale constants, and resolution site
 * patching directly with zero bridge structs.
 *
 * On __i386__ builds every entry point uses target("no-sse,no-mmx") so callers
 * without occ_xsave stay x87/integer-only and strictly Pentium III safe.
 */

#ifdef __i386__
#define RM_NO_SSE __attribute__((target("no-sse,no-mmx")))
#else
#define RM_NO_SSE
#endif

#if defined(__i386__)
typedef u32 rm_uptr;
#else
#include <stdint.h>
typedef uintptr_t rm_uptr;
#endif

#define RM_RK_FIX      1u
#define RM_RK_HW32     2u
#define RM_RK_HH32     3u
#define RM_RK_W16      4u
#define RM_RK_H16      5u
#define RM_RK_DESC     6u
#define RM_RK_FHW      7u
#define RM_RK_FHH      8u
#define RM_RK_FINVW    9u
#define RM_RK_FINVH    10u
#define RM_RK_F4W      11u
#define RM_RK_FN12W    12u
#define RM_RK_FN4H     13u
#define RM_RK_F12H     14u
#define RM_RK_CODE2CE  15u
#define RM_RK_FIXANA   16u

#define RM_MODE_DWORDS   10u
#define RM_RES_MODE_CNT  5u
#define RM_MS_IDX_CNT    10u
#define RM_SEAM_IDX      9u
#ifndef RES_BOOT_MODE
#define RES_BOOT_MODE    3u
#endif

#define RM_U32_LE(v) \
    (u8)((u32)(v) & 0xFFu), (u8)(((u32)(v) >> 8) & 0xFFu), \
    (u8)(((u32)(v) >> 16) & 0xFFu), (u8)(((u32)(v) >> 24) & 0xFFu)

/* Mode table (10 dwords per row):
 *   physW, physH, present_flags, hd, effective, logW, logH, ir, capbit, ana
 * Row 6 is reserved (720P fallback; keeps 1080I FIELD at canonical index 7 and 1080F UI at 8). */
u32 res_modes[9 * RM_MODE_DWORDS] = {
     640u,  480u, 0x41u, 0u, 0u,  640u,  480u, 0u, 0x80000u, 0u, /* 0 480P (stock) */
     640u,  480u, 0x51u, 1u, 1u,  640u,  480u, 0u, 0x80000u, 1u, /* 1 480P ANA (anamorphic 16:9) */
    1280u,  720u, 0x51u, 1u, 2u,  854u,  480u, 1u, 0x20000u, 0u, /* 2 480P WIDE (854x480 -> 720p) */
    1280u,  720u, 0x51u, 1u, 3u, 1280u,  720u, 0u, 0x20000u, 0u, /* 3 720P */
    1920u, 1080u, 0x31u, 1u, 4u, 1920u, 1080u, 0u, 0x40000u, 0u, /* 4 1080I */
     640u,  480u, 0x51u, 1u, 1u,  854u,  480u, 0u, 0x80000u, 0u, /* 5 ANA UI state (internal) */
    1280u,  720u, 0x51u, 1u, 3u, 1280u,  720u, 0u, 0x20000u, 0u, /* 6 reserved (720P) */
    1920u,  540u, 0x31u, 1u, 7u, 1920u,  540u, 0u, 0x40000u, 2u, /* 7 1080I FIELD (#1189) */
    1920u,  540u, 0x31u, 1u, 7u,  960u,  540u, 0u, 0x40000u, 0u, /* 8 1080F UI state (internal) */
};

/* MSAA setting index -> D3DMULTISAMPLE_TYPE (index 9 = SEAM_IDX: no D3D AA). */
const u32 ms_types[RM_MS_IDX_CNT] = {
    0u, 0x1021u, 0x1022u, 0x1121u, 0x1222u, 0x2012u, 0x2021u, 0x2022u, 0x2222u, 0u
};
const u8 ms_ss[RM_MS_IDX_CNT] = { 0u, 0u, 0u, 0u, 0u, 1u, 1u, 1u, 1u, 0u };

/* Present parameters, viewports, UI scale constants, and mode scalars owned in C. */
u32   g_boot_pp[16];
u32   g_pp[16];
u32   viewport_phys[6]           = {   0u,   0u, 1280u, 720u, 0u, 0x3F800000u };
u32   viewport_scaled[6]         = { 160u,   0u,  960u, 720u, 0u, 0x3F800000u };
u32   viewport_loading[6]        = { 160u,   0u,  960u, 720u, 0u, 0x3F800000u };
u32   viewport_full[6]           = {   0u,   0u, 1280u, 720u, 0u, 0x3F800000u };
u32   viewport_sniper[6]         = { 272u, 100u,  640u, 480u, 0u, 0x3F800000u };
u32   viewport_sniper_numbers[6] = { 272u, 102u,  640u, 480u, 0u, 0x3F800000u };
float constants_vec23_2x[8]      = {
    1.0f / 2048.0f, 0.0f, 0.0f, 0.188f,
    0.0f, 1.0f / 640.0f, 0.0f, -0.02f
};
float scale_factor               = 1.5f;
float scale_x                    = 1.5f;
float x_offset                   = 160.0f;
float loading_scale              = 1.5f;
float loading_x_off              = 160.0f;

u32   g_res_switches;
u32   g_res_last_hr;
u32   g_res_site_mismatch;
u8    g_hd                       = 1u;
u32   g_res_flags                = 0x51u;
u32   g_cur_physW                = 1280u;
u32   g_cur_physH                = 720u;
u32   g_cur_flags                = 0x51u;
u32   g_ir;
u32   g_res_ms;
u32   g_res_bbcount;
u32   g_res_pitchW               = 1280u;
float g_bbscale_x                = 1.0f;
float g_bbscale_y                = 1.0f;
u32   g_res_forced;
u32   g_uv_inset_on              = 1u;
float g_uv_inset_u               = 0.4f;
float g_uv_inset_v               = 0.4f;
u32   g_res_343                  = 1u;
u32   g_ana;
u32   g_res_UIw                  = 960u;
u32   g_res_xoff                 = 160u;
u32   g_res_tmp;
u8    g_ir_flip                  = 1u;
u32   g_res_caps;
u32   g_res_msidx;
u32   g_req_msaa;
u32   g_res_fallbacks;
u8    g_ovl_iss[4];

#ifdef __i386__
extern u8 g_seam_on, g_seam_menu;
#ifdef TELEM
extern u8 g_seam_force;
#endif
extern u32 ui_map_pick(void);
#endif

/* Resolution site table (runtime constants that depend on W/H; stock bytes in 480P).
 * Record format: u32 addr (LE), u8 kind, u8 len, u8 stock[len], [u8 hd_or_ana[len] for FIX/FIXANA]. */
static const u8 res_site_table[] = {
    /* surface descriptors in code */
    RM_U32_LE(0x07E7EB), RM_RK_DESC, 4u, 0x7Fu, 0xF2u, 0x1Du, 0x27u,
    RM_U32_LE(0x0D3986), RM_RK_DESC, 4u, 0x7Fu, 0xF2u, 0x1Du, 0x27u,
    RM_U32_LE(0x0D4F90), RM_RK_DESC, 4u, 0x7Fu, 0xF2u, 0x1Du, 0x27u,
    /* full-screen rects */
    RM_U32_LE(0x0BC6B6), RM_RK_W16,  2u, 0x80u, 0x02u,
    RM_U32_LE(0x0BC6C2), RM_RK_H16,  2u, 0xE0u, 0x01u,
    RM_U32_LE(0x107868), RM_RK_W16,  2u, 0x80u, 0x02u,
    RM_U32_LE(0x107874), RM_RK_H16,  2u, 0xE0u, 0x01u,
    /* half-screen floats */
    RM_U32_LE(0x06885E), RM_RK_FHW,  4u, 0x00u, 0x00u, 0xA0u, 0x43u,
    RM_U32_LE(0x06886F), RM_RK_FHH,  4u, 0x00u, 0x00u, 0x70u, 0x43u,
    RM_U32_LE(0x075F4A), RM_RK_FHW,  4u, 0x00u, 0x00u, 0xA0u, 0x43u,
    RM_U32_LE(0x075F52), RM_RK_FHH,  4u, 0x00u, 0x00u, 0x70u, 0x43u,
    RM_U32_LE(0x076502), RM_RK_FHW,  4u, 0x00u, 0x00u, 0xA0u, 0x43u,
    RM_U32_LE(0x07650A), RM_RK_FHH,  4u, 0x00u, 0x00u, 0x70u, 0x43u,
    RM_U32_LE(0x07DA52), RM_RK_FHW,  4u, 0x00u, 0x00u, 0xA0u, 0x43u,
    RM_U32_LE(0x07DA5E), RM_RK_FHH,  4u, 0x00u, 0x00u, 0x70u, 0x43u,
    /* quarter-size effect buffer (planar reflections / cloak) quad + VS consts */
    RM_U32_LE(0x07D3F3), RM_RK_HW32, 4u, 0x40u, 0x01u, 0x00u, 0x00u,
    RM_U32_LE(0x07D418), RM_RK_HH32, 4u, 0xF0u, 0x00u, 0x00u, 0x00u,
    RM_U32_LE(0x07D41D), RM_RK_HW32, 4u, 0x40u, 0x01u, 0x00u, 0x00u,
    RM_U32_LE(0x07D443), RM_RK_HH32, 4u, 0xF0u, 0x00u, 0x00u, 0x00u,
    RM_U32_LE(0x07D2EE), RM_RK_F4W,  4u, 0xCDu, 0xCCu, 0xCCu, 0x3Bu,
    RM_U32_LE(0x07D2FE), RM_RK_FN12W,4u, 0x66u, 0x66u, 0x80u, 0xBFu,
    RM_U32_LE(0x07D30A), RM_RK_FN4H, 4u, 0x89u, 0x88u, 0x08u, 0xBCu,
    RM_U32_LE(0x07D316), RM_RK_F12H, 4u, 0x89u, 0x88u, 0x80u, 0x3Fu,
    /* .rdata reciprocals (cloak) */
    RM_U32_LE(0x1F0C10), RM_RK_FINVH,4u, 0x89u, 0x88u, 0x08u, 0x3Bu,
    RM_U32_LE(0x1F0C14), RM_RK_FINVW,4u, 0xCDu, 0xCCu, 0xCCu, 0x3Au,
    /* pillarbox rect code rewrite */
    RM_U32_LE(0x02CE44), RM_RK_CODE2CE, 19u,
        0x74u, 0x23u, 0xA1u, 0x5Cu, 0x8Cu, 0x1Fu, 0x00u, 0x89u, 0x44u, 0x24u,
        0x18u, 0x8Bu, 0x5Cu, 0x24u, 0x18u, 0x66u, 0x8Bu, 0x6Cu, 0x24u,
    /* split screen divider skip (JLE -> JMP) only in HD (SPLITSCREEN_DIVIDER_PATCH) */
    RM_U32_LE(0x0D6A7A), RM_RK_FIX, 1u, 0x7Eu, 0xEBu,
    /* anamorphic aspect (#1189: 0x05C69F fdivr [0x1f0a78] -> [0x1ee700]) */
    RM_U32_LE(0x10E32B), RM_RK_FIXANA, 3u, 0x00u, 0xE7u, 0x1Eu, 0xA0u, 0xA0u, 0x1Fu,
    RM_U32_LE(0x10E337), RM_RK_FIXANA, 3u, 0x00u, 0xE7u, 0x1Eu, 0xA0u, 0xA0u, 0x1Fu,
    RM_U32_LE(0x1EE700), RM_RK_FIXANA, 4u, 0x00u, 0x00u, 0x00u, 0x3Fu, 0x00u, 0x00u, 0x40u, 0x3Fu,
    RM_U32_LE(0x05C69F), RM_RK_FIXANA, 3u, 0x78u, 0x0Au, 0x1Fu, 0x00u, 0xE7u, 0x1Eu,
    /* terminator */
    0u, 0u, 0u, 0u
};

static RM_NO_SSE u32 rm_f2u(float f) {
    u32 u;
    __builtin_memcpy(&u, &f, 4u);
    return u;
}

static RM_NO_SSE float rm_u2f(u32 u) {
    float f;
    __builtin_memcpy(&f, &u, 4u);
    return f;
}

static RM_NO_SSE void rm_copy_bytes(u8 *dst, const u8 *src, u32 n) {
    u32 i;
    for (i = 0; i < n; i++) {
        dst[i] = src[i];
    }
}

static RM_NO_SSE int rm_bytes_eq(const u8 *a, const u8 *b, u32 n) {
    u32 i;
    for (i = 0; i < n; i++) {
        if (a[i] != b[i]) {
            return 0;
        }
    }
    return 1;
}

static RM_NO_SSE void rm_put_u16(u8 *dst, u16 v) {
    dst[0] = (u8)(v & 0xFFu);
    dst[1] = (u8)((v >> 8) & 0xFFu);
}

static RM_NO_SSE void rm_put_u32(u8 *dst, u32 v) {
    dst[0] = (u8)(v & 0xFFu);
    dst[1] = (u8)((v >> 8) & 0xFFu);
    dst[2] = (u8)((v >> 16) & 0xFFu);
    dst[3] = (u8)((v >> 24) & 0xFFu);
}

static RM_NO_SSE float rm_ssf(u32 ms, float s, u32 shift) {
    if (ms & 0x2000u) {
        u32 f = (ms >> shift) & 0xFu;
        if (f > 1u) {
            s *= (float)f;
        }
    }
    return s;
}

static RM_NO_SSE float rm_inset(float s) {
    if (s > 1.01f) {
        return 0.5f - (0.15f / s);
    }
    return 0.0f;
}

/* #1189: Effective display height for square-pixel sniper aspect math (540 -> 1080 when ana==2). */
static RM_NO_SSE u32 rm_eff_disp_h(u32 h, u32 ana) {
    return (ana == 2u) ? (h << 1) : h;
}

RM_NO_SSE void res_compute(u32 mode_idx) {
    const u32 *m = res_modes + (mode_idx * RM_MODE_DWORDS);
    u32 physW = m[0];
    u32 physH = m[1];
    u32 flags = m[2];
    u8  hd    = (u8)(m[3] & 0xFFu);
    u32 W     = m[5];
    u32 H     = m[6];
    u32 ir    = m[7];
    u32 ana   = m[9];
    u32 uiw;
    s32 xoff;
    u32 eff_h, sw, msidx, ms, pitch_x, u_bits, v_bits;
    s32 sx, sy;
    float ui_sx, ui_sy, u_ins, v_ins;

    g_res_physW = (s32)physW;
    g_res_physH = (s32)physH;
    g_res_flags = flags;
    g_hd        = hd;
    g_ir        = ir;
    g_ana       = ana;

    if (ana == 2u) {
        g_ana_k    = rm_u2f(0x40000000u); /* 2.0: 1920x540 -> 1920x1080 2x vertical stretch */
        g_ana_ik   = rm_u2f(0x3F000000u); /* 0.5 */
        g_ana_1mik = rm_u2f(0x3F000000u); /* 0.5 */
        g_sun_hx   = rm_u2f(0x42800000u); /* 64.0 */
    } else if (ana) {
        g_ana_k    = rm_u2f(0x3F400000u); /* 0.75 */
        g_ana_ik   = rm_u2f(0x3FAAAAABu); /* 1.3333334 */
        g_ana_1mik = rm_u2f(0xBEAAAAABu); /* -0.3333333 */
        g_sun_hx   = rm_u2f(0x41C00000u); /* 24.0 */
    } else {
        g_ana_k    = rm_u2f(0x3F800000u); /* 1.0 */
        g_ana_ik   = rm_u2f(0x3F800000u); /* 1.0 */
        g_ana_1mik = 0.0f;
        g_sun_hx   = rm_u2f(0x42000000u); /* 32.0 */
    }

    g_res_W = (s32)W;
    g_res_H = (s32)H;

    uiw = (flags & 0x10u) ? ((W * 3u) >> 2) : W;
    xoff = ((s32)(W - uiw)) >> 1;
    g_res_UIw  = uiw;
    g_res_xoff = (u32)xoff;

    viewport_scaled[0]  = (u32)xoff;
    viewport_scaled[1]  = 0u;
    viewport_scaled[2]  = uiw;
    viewport_scaled[3]  = H;
    viewport_loading[0] = (u32)xoff;
    viewport_loading[1] = 0u;
    viewport_loading[2] = uiw;
    viewport_loading[3] = H;
    viewport_full[0]    = 0u;
    viewport_full[1]    = 0u;
    viewport_full[2]    = W;
    viewport_full[3]    = H;
    viewport_phys[0]    = 0u;
    viewport_phys[1]    = 0u;
    viewport_phys[2]    = physW;
    viewport_phys[3]    = physH;

    eff_h = rm_eff_disp_h(H, ana);
    sw = (uiw * (640u * 3u)) / (eff_h * 4u);
    viewport_sniper[2]         = sw;
    viewport_sniper[3]         = 480u; /* #1394: reset height idempotently so hybrid_hud_720 never compounds physH/720 */
    viewport_sniper_numbers[2] = sw;
    viewport_sniper_numbers[3] = 480u;

    sx = (((s32)(W - sw)) >> 1) - ((((s32)W - 640) * 3) / 40);
    viewport_sniper[0]         = (u32)sx;
    viewport_sniper_numbers[0] = (u32)sx;

    sy = (((s32)(H - 480u)) >> 1) - (s32)((H - 480u) / 12u);
    viewport_sniper[1]         = (u32)sy;
    viewport_sniper_numbers[1] = (u32)(sy + 2);

    constants_vec23_2x[0] = 0.625f / (float)W;
    constants_vec23_2x[5] = 1.125f / (float)H;

    g_res_343 = (H == 720u) ? 1u : 0u;

    msidx = g_req_msaa;
    if (msidx >= RM_MS_IDX_CNT) {
        msidx = 0u;
    }
    if (g_force_plain != 0u) {
        msidx = 0u;
    }
    g_res_msidx = msidx;

    if ((physH >= 1080u || ana == 2u) && msidx != RM_SEAM_IDX) {
        msidx = 0u;
    }
    if (ir != 0u && ms_ss[msidx] != 0u) {
        msidx = 1u;
    }
    g_res_msidx = msidx;
    g_seam_on   = (msidx == RM_SEAM_IDX) ? 1u : 0u;

#ifdef TELEM
    if (g_seam_force != 0u) {
        g_seam_on = (g_seam_force == 1u) ? 1u : 0u;
    }
#endif
    g_seam_menu = g_seam_on;

    ms = ms_types[msidx];
    if (ms == 0u && ir != 0u && g_ir_flip == 0u) {
        ms = 0x2011u;
    }
    g_res_ms = ms;

    pitch_x = (ms != 0u) ? ((ms >> 4) & 0xFu) : 1u;
    g_res_pitchW = pitch_x * physW;
    g_res_bbcount = (g_force_plain != 0u) ? 0u : 2u;

    g_bbscale_x = (float)W / (float)physW;
    g_bbscale_y = (float)H / (float)physH;

    ui_sy = (float)H / 480.0f;
    scale_factor  = ui_sy;
    loading_scale = ui_sy;
    x_offset      = (float)xoff;
    loading_x_off = (float)xoff;
    ui_sx = (float)uiw / 640.0f;
    scale_x       = ui_sx;

    u_ins = rm_inset(rm_ssf(ms, ui_sx, 4u));
    v_ins = rm_inset(rm_ssf(ms, ui_sy, 0u));

    u_bits = rm_f2u(u_ins);
    v_bits = rm_f2u(v_ins);

    if ((ms & 0x1000u) && ((((ms >> 4) & 0xFu) * (ms & 0xFu)) > 1u)) {
        u32 k045 = 0x3EE66666u; /* 0.45f */
        if (k045 > u_bits) {
            u_bits = k045;
        }
        if (k045 > v_bits) {
            v_bits = k045;
        }
    }

    g_uv_inset_u  = rm_u2f(u_bits);
    g_uv_inset_v  = rm_u2f(v_bits);
    g_uv_inset_on = ((u_bits | v_bits) != 0u) ? 1u : 0u;
}

RM_NO_SSE u32 res_site_desc(void) {
    u32 W = (u32)g_res_W;
    u32 H = (u32)g_res_H;
    return (((g_res_pitchW >> 4) - 1u) << 24) | ((H - 1u) << 12) | (W - 1u);
}

RM_NO_SSE void res_site_value(u32 kind, u8 *dst) {
    u32 W = (u32)g_res_W;
    u32 H = (u32)g_res_H;

    switch (kind) {
    case RM_RK_HW32:
        rm_put_u32(dst, W >> 1);
        break;
    case RM_RK_HH32:
        rm_put_u32(dst, H >> 1);
        break;
    case RM_RK_W16:
        rm_put_u16(dst, (u16)(W & 0xFFFFu));
        break;
    case RM_RK_H16:
        rm_put_u16(dst, (u16)(H & 0xFFFFu));
        break;
    case RM_RK_DESC:
        rm_put_u32(dst, res_site_desc());
        break;
    case RM_RK_FHW:
        rm_put_u32(dst, rm_f2u((float)(W >> 1)));
        break;
    case RM_RK_FHH:
        rm_put_u32(dst, rm_f2u((float)(H >> 1)));
        break;
    case RM_RK_FINVW:
        rm_put_u32(dst, rm_f2u(1.0f / (float)W));
        break;
    case RM_RK_FINVH:
        rm_put_u32(dst, rm_f2u(1.0f / (float)H));
        break;
    case RM_RK_F4W:
        rm_put_u32(dst, rm_f2u(4.0f / (float)W));
        break;
    case RM_RK_FN12W:
        rm_put_u32(dst, rm_f2u(-(1.0f + (2.0f / (float)W))));
        break;
    case RM_RK_FN4H:
        rm_put_u32(dst, rm_f2u(-4.0f / (float)H));
        break;
    case RM_RK_F12H:
        rm_put_u32(dst, rm_f2u(1.0f + (2.0f / (float)H)));
        break;
    case RM_RK_CODE2CE: {
        u32 xoff = g_res_xoff;
        dst[0] = 0xBBu;
        rm_put_u32(dst + 1, xoff);
        dst[5] = 0xBFu;
        rm_put_u32(dst + 6, xoff + g_res_UIw);
        dst[10] = 0x31u;
        dst[11] = 0xEDu;
        dst[12] = 0xB8u;
        rm_put_u32(dst + 13, H);
        dst[17] = 0xEBu;
        dst[18] = 0x63u;
        break;
    }
    default:
        break;
    }
}

RM_NO_SSE void res_apply_sites(u32 verify) {
    const u8 *p = res_site_table;

    for (;;) {
        u32 addr = (u32)p[0] | ((u32)p[1] << 8) | ((u32)p[2] << 16) | ((u32)p[3] << 24);
        u8  kind, len;
        const u8 *stock;
        u8 *dst;

        if (addr == 0u) {
            break;
        }
        kind  = p[4];
        len   = p[5];
        stock = p + 6;
        dst   = (u8 *)(rm_uptr)addr;

        if (verify && !rm_bytes_eq(dst, stock, len)) {
            g_res_site_mismatch++;
        } else if (kind == RM_RK_FIXANA) {
            if (addr == 0x1EE700u && g_ana == 2u) {
                rm_put_u32(dst, 0x40000000u); /* #1189: 2.0f -> 2.0 / (1920/540) = 9/16 */
            } else {
                rm_copy_bytes(dst, (g_ana != 0u) ? (stock + len) : stock, len);
            }
        } else if (g_hd == 0u) {
            rm_copy_bytes(dst, stock, len);
        } else if (kind == RM_RK_FIX) {
            rm_copy_bytes(dst, stock + len, len);
        } else {
            res_site_value(kind, dst);
        }

        p = stock + len + ((kind == RM_RK_FIX || kind == RM_RK_FIXANA) ? len : 0u);
    }
}

#ifdef __i386__
RM_NO_SSE void res_apply_sites_wp(u32 verify) {
    u32 cr0, flags;
    __asm__ volatile("pushfl\n\tpopl %0\n\tcli\n\tmovl %%cr0, %1" : "=r"(flags), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & 0xFFFEFFFFu) : "memory");
    res_apply_sites(verify); /* cli-bounded: fixed-size site table */
    __asm__ volatile("movl %0, %%cr0\n\tpushl %1\n\tpopfl" :: "r"(cr0), "r"(flags) : "memory", "cc");
}

/* Boot: called from kernel_init (WP handled here). */
RM_NO_SSE void res_boot_init(void) {
    u32 cr0, flags;
    __asm__ volatile("pushfl\n\tpopl %0\n\tcli\n\tmovl %%cr0, %1" : "=r"(flags), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & 0xFFFEFFFFu) : "memory");
    res_compute(RES_BOOT_MODE); /* cli-bounded: fixed-size boot mode table */
    res_apply_sites(1u);        /* cli-bounded: fixed-size site table */
    __asm__ volatile("movl %0, %%cr0\n\tpushl %1\n\tpopfl" :: "r"(cr0), "r"(flags) : "memory", "cc");
}

/* Pick MENU/SP/MP setting by current map type -> pending mode switch. */
RM_NO_SSE void res_request_for_map(void) {
    u32 pick, res_idx, eff, caps;
    if (g_loading_override != 0u) {
        g_loading_req = 1u;
        return;
    }
    pick = ui_map_pick();
    g_req_msaa = (pick >> 8) & 0xFFu;
    res_idx = pick & 0xFFu;
    if (res_idx >= RM_RES_MODE_CNT && res_idx != 7u) {
        res_idx = RES_BOOT_MODE;
    }
    eff = res_modes[res_idx * RM_MODE_DWORDS + 4u];
    caps = ((u32 (__attribute__((stdcall)) *)(void))0x189F80u)(); /* D3D_GETDISPCAPS */
    g_res_caps = caps;
    if ((caps & 0xFFu) == 4u) {
        u32 capbit = res_modes[eff * RM_MODE_DWORDS + 8u];
        if ((caps & capbit) == 0u) {
            *(volatile u32 *)0x18F150u |= capbit; /* D3D_CAPS_CACHE */
            g_res_forced++;
        }
    }
    g_res_pending = eff;
}

/* AA/backbuffer-copy quad builder hook (3 CALL sites in Present's AA path: stdcall(push, sx, sy, rect)). */
RM_NO_SSE u32 __attribute__((stdcall)) aa_copy_hook(u32 push, u32 sx, u32 sy, const s32 *rect) {
    typedef u32 (__attribute__((stdcall)) *aa_quad_fn)(u32, u32, u32, const s32 *);
    u32 ret;
    if (g_aa1x_pres != 0u) {
        return ((aa_quad_fn)0x185100u)(push, 1u, 1u, rect);
    }
    ret = ((aa_quad_fn)0x185100u)(push, sx, sy, rect);
    if (g_ir != 0u && ret == (push + (0x26u * 4u))) {
        float *v = (float *)(rm_uptr)push;
        float bx = g_bbscale_x, by = g_bbscale_y;
        v[0x1A] *= bx; v[0x1E] *= bx; v[0x22] *= bx;
        v[0x1B] *= by; v[0x1F] *= by; v[0x23] *= by;
    }
    return ret;
}

/* #1189: q_check_view_frustum_culling (0x05C03A) portal X-aspect hook â€” multiply (H/W)/tan_y by g_ana_k. */
__asm__(".text\n"
        ".globl ana_portal_rect_hook\n"
        "ana_portal_rect_hook:\n"
        "    fmul  %st(1), %st(0)\n"
        "    fmuls g_ana_k\n"
        "    fld   %st(0)\n"
        "    fmuls (%edx)\n"
        "    ret\n");
#endif
