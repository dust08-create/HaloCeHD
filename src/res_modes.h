/* res_modes.h - shared struct rm_ctx and C entry declarations for res_modes.c (gpu module, #55 Wave 5).
 * Included by src/gpu_hybrid.c, src/res_modes.c, and src/ui_menu.c so C modules read
 * boot-cached g_rm_ctx directly without reordering src/occ.c or duplicating bridge tables. */
#ifndef H7_RES_MODES_H
#define H7_RES_MODES_H

#ifdef __i386__
#define RM_NO_SSE __attribute__((target("no-sse,no-mmx")))
#else
#define RM_NO_SSE
#endif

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

extern const struct rm_ctx *g_rm_ctx;
RM_NO_SSE void rm_compute_c(const struct rm_ctx *c, u32 mode_idx);
#if defined(__i386__)
RM_NO_SSE void rm_request_for_map_c(void);
#endif

#endif /* H7_RES_MODES_H */
