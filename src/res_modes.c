/* res_modes.c - resolution mode computation, site patching, request & AA-copy
 * scaling migrated from src/asm/30_res_modes.asm (#55).
 *
 * Included from src/occ.c. On __i386__ builds every entry point and helper
 * uses target("no-sse,no-mmx") so ASM callers without occ_xsave stay x87-only
 * and strictly Pentium III safe. All cross-file symbols and tables remain
 * defined in 30_res_modes.asm and are passed through struct rm_ctx.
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

#define RM_MODE_DWORDS 10u

/* Layout matches rm_ctx in src/asm/30_res_modes.asm (32-bit pointers on x86). */
struct rm_ctx {
    const u32 *res_modes;
    const u8  *res_site_table;
    const u32 *ms_types;
    const u8  *ms_ss;
    u32        res_mode_count;
    u32        res_boot_mode;
    u32        ms_idx_count;
    u32        seam_idx;

    u32 *g_res_W;
    u32 *g_res_H;
    u32 *g_res_physW;
    u32 *g_res_physH;
    u32 *g_res_flags;
    u8  *g_hd;
    u32 *g_ir;
    u32 *g_ana;
    u32 *g_res_UIw;
    u32 *g_res_xoff;
    u32 *g_res_343;
    u32 *g_res_msidx;
    u32 *g_res_ms;
    u32 *g_res_pitchW;
    u32 *g_res_bbcount;
    u32 *g_res_forced;
    u32 *g_res_caps;
    u32 *g_res_pending;
    u32 *g_res_site_mismatch;
    u32 *g_req_msaa;
    u32 *g_force_plain;
    u8  *g_ir_flip;

    float *g_bbscale_x;
    float *g_bbscale_y;
    float *scale_factor;
    float *loading_scale;
    float *x_offset;
    float *loading_x_off;
    float *scale_x;
    float *g_uv_inset_u;
    float *g_uv_inset_v;
    u32   *g_uv_inset_on;

    u32 *g_ana_k;
    u32 *g_ana_ik;
    u32 *g_ana_1mik;
    u32 *g_sun_hx;

    u32 *viewport_scaled;
    u32 *viewport_loading;
    u32 *viewport_full;
    u32 *viewport_phys;
    u32 *viewport_sniper;
    u32 *viewport_sniper_numbers;
    float *constants_vec23_2x;

    u8  *g_seam_on;
    u8  *g_seam_menu;
    u8  *g_seam_force;   /* NULL in non-TELEM builds */

    u32 *d3d_caps_cache;
    u32  telem_on;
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

RM_NO_SSE void rm_compute_c(const struct rm_ctx *c, u32 mode_idx) {
    const u32 *m = c->res_modes + (mode_idx * RM_MODE_DWORDS);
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

    *c->g_res_physW = physW;
    *c->g_res_physH = physH;
    *c->g_res_flags = flags;
    *c->g_hd        = hd;
    *c->g_ir        = ir;
    *c->g_ana       = ana;

    if (ana == 2u) {
        *c->g_ana_k    = 0x40000000u; /* 2.0: 1920x540 -> 1920x1080 2x vertical stretch */
        *c->g_ana_ik   = 0x3F000000u; /* 0.5 */
        *c->g_ana_1mik = 0x3F000000u; /* 0.5 */
        *c->g_sun_hx   = 0x42800000u; /* 64.0 */
    } else if (ana) {
        *c->g_ana_k    = 0x3F400000u; /* 0.75 */
        *c->g_ana_ik   = 0x3FAAAAABu; /* 1.3333334 */
        *c->g_ana_1mik = 0xBEAAAAABu; /* -0.3333333 */
        *c->g_sun_hx   = 0x41C00000u; /* 24.0 */
    } else {
        *c->g_ana_k    = 0x3F800000u; /* 1.0 */
        *c->g_ana_ik   = 0x3F800000u; /* 1.0 */
        *c->g_ana_1mik = 0u;
        *c->g_sun_hx   = 0x42000000u; /* 32.0 */
    }

    *c->g_res_W = W;
    *c->g_res_H = H;

    uiw = (flags & 0x10u) ? ((W * 3u) >> 2) : W;
    xoff = ((s32)(W - uiw)) >> 1;
    *c->g_res_UIw  = uiw;
    *c->g_res_xoff = (u32)xoff;

    c->viewport_scaled[0]  = (u32)xoff;
    c->viewport_scaled[1]  = 0u;
    c->viewport_scaled[2]  = uiw;
    c->viewport_scaled[3]  = H;
    c->viewport_loading[0] = (u32)xoff;
    c->viewport_loading[1] = 0u;
    c->viewport_loading[2] = uiw;
    c->viewport_loading[3] = H;
    c->viewport_full[0]    = 0u;
    c->viewport_full[1]    = 0u;
    c->viewport_full[2]    = W;
    c->viewport_full[3]    = H;
    c->viewport_phys[0]    = 0u;
    c->viewport_phys[1]    = 0u;
    c->viewport_phys[2]    = physW;
    c->viewport_phys[3]    = physH;

    eff_h = rm_eff_disp_h(H, ana);
    sw = (uiw * (640u * 3u)) / (eff_h * 4u);
    c->viewport_sniper[2]         = sw;
    c->viewport_sniper[3]         = 480u; /* #1394: reset height idempotently so hybrid_hud_720 never compounds physH/720 */
    c->viewport_sniper_numbers[2] = sw;
    c->viewport_sniper_numbers[3] = 480u;

    sx = (((s32)(W - sw)) >> 1) - ((((s32)W - 640) * 3) / 40);
    c->viewport_sniper[0]         = (u32)sx;
    c->viewport_sniper_numbers[0] = (u32)sx;

    sy = (((s32)(H - 480u)) >> 1) - (s32)((H - 480u) / 12u);
    c->viewport_sniper[1]         = (u32)sy;
    c->viewport_sniper_numbers[1] = (u32)(sy + 2);

    c->constants_vec23_2x[0] = 0.625f / (float)W;
    c->constants_vec23_2x[5] = 1.125f / (float)H;

    *c->g_res_343 = (H == 720u) ? 1u : 0u;

    msidx = *c->g_req_msaa;
    if (msidx >= c->ms_idx_count) {
        msidx = 0u;
    }
    if (*c->g_force_plain != 0u) {
        msidx = 0u;
    }
    *c->g_res_msidx = msidx;

    if ((physH >= 1080u || ana == 2u) && msidx != c->seam_idx) {
        msidx = 0u;
    }
    if (ir != 0u && c->ms_ss[msidx] != 0u) {
        msidx = 1u;
    }
    *c->g_res_msidx = msidx;
    *c->g_seam_on   = (msidx == c->seam_idx) ? 1u : 0u;

    if (c->telem_on && c->g_seam_force != (u8 *)0) {
        u8 frc = *c->g_seam_force;
        if (frc != 0u) {
            *c->g_seam_on = (frc == 1u) ? 1u : 0u;
        }
    }
    *c->g_seam_menu = *c->g_seam_on;

    ms = c->ms_types[msidx];
    if (ms == 0u && ir != 0u && *c->g_ir_flip == 0u) {
        ms = 0x2011u;
    }
    *c->g_res_ms = ms;

    pitch_x = (ms != 0u) ? ((ms >> 4) & 0xFu) : 1u;
    *c->g_res_pitchW = pitch_x * physW;
    *c->g_res_bbcount = (*c->g_force_plain != 0u) ? 0u : 2u;

    *c->g_bbscale_x = (float)W / (float)physW;
    *c->g_bbscale_y = (float)H / (float)physH;

    ui_sy = (float)H / 480.0f;
    *c->scale_factor  = ui_sy;
    *c->loading_scale = ui_sy;
    *c->x_offset      = (float)xoff;
    *c->loading_x_off = (float)xoff;
    ui_sx = (float)uiw / 640.0f;
    *c->scale_x       = ui_sx;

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

    *c->g_uv_inset_u  = rm_u2f(u_bits);
    *c->g_uv_inset_v  = rm_u2f(v_bits);
    *c->g_uv_inset_on = ((u_bits | v_bits) != 0u) ? 1u : 0u;
}

RM_NO_SSE void rm_site_value_c(const struct rm_ctx *c, u32 kind, u8 *dst) {
    u32 W = *c->g_res_W;
    u32 H = *c->g_res_H;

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
    case RM_RK_DESC: {
        u32 desc = (((*c->g_res_pitchW >> 4) - 1u) << 24) |
                   ((H - 1u) << 12) |
                   (W - 1u);
        rm_put_u32(dst, desc);
        break;
    }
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
        u32 xoff = *c->g_res_xoff;
        dst[0] = 0xBBu;
        rm_put_u32(dst + 1, xoff);
        dst[5] = 0xBFu;
        rm_put_u32(dst + 6, xoff + *c->g_res_UIw);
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

RM_NO_SSE void rm_apply_sites_c(const struct rm_ctx *c, u32 verify) {
    const u8 *p = c->res_site_table;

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
            (*c->g_res_site_mismatch)++;
        } else if (kind == RM_RK_FIXANA) {
            if (addr == 0x1EE700u && *c->g_ana == 2u) {
                rm_put_u32(dst, 0x40000000u); /* #1189: 2.0f -> 2.0 / (1920/540) = 9/16 (exact 16:9 + exact portal shear) */
            } else {
                rm_copy_bytes(dst, (*c->g_ana != 0u) ? (stock + len) : stock, len);
            }
        } else if (*c->g_hd == 0u) {
            rm_copy_bytes(dst, stock, len);
        } else if (kind == RM_RK_FIX) {
            rm_copy_bytes(dst, stock + len, len);
        } else {
            rm_site_value_c(c, kind, dst);
        }

        p = stock + len + ((kind == RM_RK_FIX || kind == RM_RK_FIXANA) ? len : 0u);
    }
}

RM_NO_SSE u32 rm_pick_mode_c(const struct rm_ctx *c, u32 pick) {
    u32 res_idx = pick & 0xFFu;
    u32 msaa    = (pick >> 8) & 0xFFu;
    *c->g_req_msaa = msaa;
    if (res_idx >= c->res_mode_count && res_idx != 7u) {
        res_idx = c->res_boot_mode;
    }
    return c->res_modes[res_idx * RM_MODE_DWORDS + 4u];
}

RM_NO_SSE void rm_finish_req_c(const struct rm_ctx *c, u32 eff_mode, u32 caps) {
    *c->g_res_caps = caps;
    if ((caps & 0xFFu) == 4u) {
        u32 capbit = c->res_modes[eff_mode * RM_MODE_DWORDS + 8u];
        if ((caps & capbit) == 0u) {
            *c->d3d_caps_cache |= capbit;
            (*c->g_res_forced)++;
        }
    }
    *c->g_res_pending = eff_mode;
}

RM_NO_SSE void rm_aa_copy_scale_c(const struct rm_ctx *c, u32 push, u32 ret_eax) {
    float *v;
    float sx, sy;

    if (*c->g_ir == 0u) {
        return;
    }
    if (ret_eax != (push + (0x26u * 4u))) {
        return;
    }
    v  = (float *)(rm_uptr)push;
    sx = *c->g_bbscale_x;
    sy = *c->g_bbscale_y;
    v[0x1A] *= sx;
    v[0x1E] *= sx;
    v[0x22] *= sx;
    v[0x1B] *= sy;
    v[0x1F] *= sy;
    v[0x23] *= sy;
}

/* Boot-initialized pointer to rm_ctx in 30_res_modes.asm (set once in kernel_init). */
const struct rm_ctx *g_rm_ctx;

extern u32 ui_map_pick(void);
extern u32 dyn_request_c(u32 mode);

/* #55 Wave 1: pure C res_request_for_map (replaces 30_res_modes.asm res_request_for_map + 33_dyn_res.asm dyn_request). */
RM_NO_SSE void res_request_for_map_c(void) {
    u32 mode, caps;
    if (g_loading_override) {
        g_loading_req = 1u;
        return;
    }
    mode = rm_pick_mode_c(g_rm_ctx, ui_map_pick());
    mode = dyn_request_c(mode);
    caps = ((u32 (__attribute__((stdcall)) *)(void))0x00189F80u)();
    rm_finish_req_c(g_rm_ctx, mode, caps);
}
