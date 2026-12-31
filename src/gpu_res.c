/* gpu_res.c - resolution-switch state, the screen-alias sync and the loading-screen override (gpu module; #included by occ.c after fb_pool.c).
 * Ported from 51_fb_pool.asm and the data blocks of 30_res_modes.asm / 34_msaa_resolve.asm (#397, D-arch-118). C owns the storage; the asm
 * keeps `equ` aliases in 51_fb_pool.asm (the #370 pattern) while asm code still reads and writes it.
 * Integer-only (no SSE / MMX): sync_screen_alias is called from the present hook like the asm routine it replaces (eax / ecx / edx change);
 * loading_tick / loading_present are called through register-preserving stubs in 51_fb_pool.asm, which also make the two asm calls
 * (bc_add, res_request_for_map) their results ask for. */
#ifdef H7_ZOOM_HOSTTEST
#include <stdint.h>
typedef uint8_t  u8;
typedef int32_t  s32;
typedef uint32_t u32;
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define RES_BOOT_MODE  3u                /* 720P */

u32 g_res_cur = RES_BOOT_MODE;           /* the resolution mode in force */
s32 g_res_W = 1280;                      /* logical (what Halo renders) */
s32 g_res_H = 720;
s32 g_res_physW = 1280;                  /* physical (signal / frame buffers) */
s32 g_res_physH = 720;
u32 g_res_pending = 0xFFFFFFFFu;         /* a mode request applied after the next Present (-1 = none) */
u32 g_cur_ms, g_cur_bbcount;             /* the allocated frame buffers' MSAA type and back-buffer count */
u32 g_force_plain;                       /* loading override: 720P, no MSAA, no triple buffering */
u32 g_resolve_surf[6];                   /* D3DSurface header of the MSAA -> 1x resolve target (+4 = Data) */
u32 g_loading_override;                  /* 1 = the loading screen forced plain 720P and deferred the map's mode */
u32 g_loading_req;                       /* a mode request arrived during the override (written by res_request_for_map; never read) */
u8  g_loading_seen;                      /* the loading screen drew this frame */

/* ---------------------------------------------------------------------------
 * SCREEN ALIAS SYNC - fixes the "zoom RT" corruption / flicker.
 * Halo's render-target / texture case 0 ("screen", used e.g. by the weapon zoom effect and the quarter-size downsample) samples the
 * CURRENT back buffer through two surface descriptors used by frame parity: tex = alias[g_frame_count & 1] (0x2E359C / 0x2E35A0,
 * 0x7E790 case 0). alias1.data is set once at init, alias0.data lazily on first use (if 0) and never again. After a mode switch (frame
 * buffers reallocated) or with a 3-buffer flip chain the parity does not match -> every other frame reads freed / wrong memory.
 * Called after every Present (rasterizer_present increments the frame counter 0x1F8C70 right after): point the descriptor for the NEXT
 * frame at the back buffer that frame will render into.
 * ------------------------------------------------------------------------- */
void sync_screen_alias(void)
{
    volatile u32 *const alias = (volatile u32 *)STK_SCREEN_ALIAS;     /* two descriptor pointers (frame parity) */
    u32 data = g_resolve_surf[1];
    volatile u32 *d;
    if (data) {                                               /* MSAA -> 1x resolve surface: both parity aliases */
        if ((d = (volatile u32 *)alias[0])) d[1] = data;
        if ((d = (volatile u32 *)alias[1])) d[1] = data;
        return;
    }
    d = (volatile u32 *)*(volatile u32 *)0x2E35A4;            /* back buffer surface (D3D swaps its Data) */
    if (!d) return;
    data = d[1];
    if ((d = (volatile u32 *)alias[(*(volatile u32 *)0x1F8C70 + 1u) & 1u])) d[1] = data;   /* frame counter: incremented after us */
}

/* ---------------------------------------------------------------------------
 * LOADING SCREEN OVERRIDE
 * The loading screen (front-buffer feedback sweep) only works in plain 720P (hw: broken in every other menu mode, incl. MSAA and stock
 * 480P). Show it in plain 720P (no MSAA / TB, g_force_plain): the first loading frame requests 720P, map / menu requests are deferred,
 * and once a present happens with no loading frame the real mode for the loaded map is requested.
 * ------------------------------------------------------------------------- */
/* loading_screen_wrapper, every loading frame. Returns 1 when the override started: the stub adds the BC_LOADING breadcrumb. */
u32 loading_tick(void)
{
    g_loading_seen = 1;
    if (g_loading_override) return 0;
    if (g_res_cur == RES_BOOT_MODE && !g_cur_ms && !g_cur_bbcount) return 0;   /* already plain 720P */
    g_loading_override = 1;
    g_force_plain = 1;
    g_loading_req = 0;
    g_res_pending = RES_BOOT_MODE;
    return 1;
}

/* after every Present, with this frame's seen flag still set. Returns 1 when the override ended: the stub requests the map's mode
 * (res_request_for_map) with the override already off. */
u32 loading_present(void)
{
    u32 end = g_loading_override && !g_loading_seen;
    if (end) { g_loading_override = 0; g_force_plain = 0; }
    g_loading_seen = 0;
    return end;
}

/* ---------------------------------------------------------------------------
 * A2 ALPHA TEST for blended draws (was src/asm/48_alpha_test.asm):
 * Force ALPHA_TEST GREATER 0 when blending SRC_ALPHA * src + (1-SRC_ALPHA | ONE) * dst
 * with ADD and neither depth nor stencil writes, so alpha=0 fragments discard early.
 * Restored from D3D's render-state cache on the next non-qualifying draw or AA-copy setup.
 * ------------------------------------------------------------------------- */
#define AT_RS_BASE   ((volatile const u32 *)0x18F468)           /* [0]=AFUNC [1]=ABLEND [2]=ATEST [3]=AREF [4]=SRC [5]=DST [6]=ZWR [16]=BOP [66]=STENCIL */
#define AT_RS_SET    ((void (GC_FAST *)(u32, u32))0x1820A0)     /* D3D simple setter: ECX=0x40000|method, EDX=value (fastcall; preserves ebx/esi/edi/ebp) */

u8 g_at_forced;

void GC_FAST at_hook_c(u32 restore_only)
{
    volatile const u32 *rs = AT_RS_BASE;
    u32 v0, v1, v2, dst;
    u8 forced = 1;
    if (!restore_only
        && rs[1] != 0u                         /* blending on */
        && rs[4] == 0x302u                     /* SRCBLEND == SRC_ALPHA */
        && ((dst = rs[5]) == 0x303u || dst == 1u)   /* DSTBLEND == ONE_MINUS_SRC_ALPHA / ONE */
        && rs[16] == 0x8006u                   /* BLENDOP == FUNC_ADD */
        && (rs[6] | rs[66] | rs[2]) == 0u) {   /* ZWRITE == 0, STENCIL == 0, ATEST == 0 */
        v0 = 1u; v1 = 0x204u; v2 = 0u;         /* ALPHA_TEST_ENABLE 1, GREATER, REF 0 */
    } else {
        if (!g_at_forced) return;
        forced = 0;
        v0 = rs[2]; v1 = rs[0]; v2 = rs[3];    /* restore cached ATEST, ALPHAFUNC, AREF */
    }
    g_at_forced = forced;
    AT_RS_SET(0x40300u, v0);
    AT_RS_SET(0x4033Cu, v1);
    AT_RS_SET(0x40340u, v2);
}

/* ---------------------------------------------------------------------------
 * SCOPE-MASK ZOOM (was zoom_vsc_hook body of src/asm/50_zoom.asm):
 * Scale mask texture-transform rows by kx = ana_ik * (DYN ? physW/W : 1) and
 * ky = (DYN ? physH/H : 1) about the screen bounds centre, skipping screen
 * copies (c0/c1 == 1.0f bitwise) and stages without a bound mask bitmap.
 * ------------------------------------------------------------------------- */
u8    g_zoom_mask[4];
u32   g_zoom_param1;   /* zoom_geometry param_1 (set by geom_conditional): stage bitmaps at +0x08/+0x28/+0x34 */
float g_ana_ik = 1.0f;
float g_ana_k = 1.0f;
float g_ana_1mik = 0.0f;
float g_sun_hx = 32.0f;
float g_flare_s[2] = { 1.0f, 1.0f };

static inline u32 fbits_m(const float *p) { u32 u; __builtin_memcpy(&u, p, 4); return u; }
#endif /* !H7_ZOOM_HOSTTEST */

#ifdef H7_ZOOM_HOSTTEST
static inline u32 fbits_m(const float *p) { u32 u; __builtin_memcpy(&u, p, 4); return u; }
#endif

/* #35: Artist-intended 480p scope-mask UV scale (kx, ky) for every display/DynRes mode.
 * Stock zoom_geometry (0x06B490) maps swizzled scope masks 1:1 in screen pixels (1/mask_w,
 * 1/mask_h), shrinking the scope circle at >480p (33% smaller at 720p). Scaling by
 * base_k = 480/physH preserves the exact 480p vertical screen fraction across 480p, 480p wide,
 * 720p, DynRes (down to 240p), 1080i, and 1080i field (1920x540, ana_ik=0.5), keeping circles
 * round on 16:9 displays and invariant under 2P/4P split-screen. */
void zoom_compute_mask_scale(u32 res_cur, s32 w, s32 h, s32 physW, s32 physH, float ana_ik,
                             float *out_kx, float *out_ky)
{
    float base_k = (physH > 0) ? (480.0f / (float)physH) : 1.0f;
    float kx = ana_ik * base_k;
    float ky = base_k;
    if (res_cur == 6u && w > 0 && h > 0) {                    /* DYN_MODE */
        kx = ana_ik * ((float)physW / (float)w) * base_k;
        ky = 480.0f / (float)h;                               /* (physH / h) * (480 / physH) */
    }
    *out_kx = kx;
    *out_ky = ky;
}

/* #35: linear (non-swizzled, flag 0x10) scope masks use unnormalized texel coordinates, so
 * zoom_geometry gives them c0 = c1 = 1.0 exactly - the same bits as the screen-copy / dummy stage.
 * Those rows were skipped and the mask (the scope's black inner ticks) stayed at 480/physH of the
 * size of the swizzled mask and the blue HUD ticks.  mask[s] == 2 marks a real linear bitmap stage:
 * scale it even though c0/c1 == 1.0.  Stage 0 can still be the screen-sized dummy (zoom_geometry
 * substitutes it for the real bitmap in plain zoom): identity rows are c0 = c1 = 1.0 and
 * c3 = 0.5 + bounds origin, so those are left alone.  lin[s] = bitmap flags & 0x10 of stage s's
 * real bitmap (0 when the stage has none or uses the dummy: stages 1/2 when byte [param1+0x23] == 0).
 * x0/y0 = screen bounds origin. */
void zoom_mark_linear_masks(u8 mask[4], const float *rows, const u8 lin[3], float x0, float y0)
{
    u32 s;
    for (s = 0; s < 3u; s++, rows += 8) {
        float du, dv;
        if (mask[s] != 1u || !lin[s]) continue;
        if (fbits_m(&rows[0]) != 0x3F800000u || fbits_m(&rows[5]) != 0x3F800000u) continue;
        if (s == 0u) {
            du = rows[3] - (0.5f + x0);
            dv = rows[7] - (0.5f + y0);
            if (du > -0.015625f && du < 0.015625f && dv > -0.015625f && dv < 0.015625f) continue;
        }
        mask[s] = 2u;
    }
}

void zoom_apply_mask_rows(float *rows, const u8 mask[4], float xc, float yc, float kx, float ky)
{
    u32 s;
    if (fbits_m(&kx) == 0x3F800000u && fbits_m(&ky) == 0x3F800000u) return;
    for (s = 0; s < 3u; s++, rows += 8) {
        if (!mask[s]) continue;
        if (mask[s] == 2u || fbits_m(&rows[0]) != 0x3F800000u) { /* u: c3 += c0*xc*(1-kx); c0 *= kx */
            rows[3] += (1.0f - kx) * rows[0] * xc;
            rows[0] *= kx;
        }
        if (mask[s] == 2u || fbits_m(&rows[5]) != 0x3F800000u) { /* v: c3 += c1*yc*(1-ky); c1 *= ky */
            rows[7] += (1.0f - ky) * rows[5] * yc;
            rows[5] *= ky;
        }
    }
}

#ifndef H7_ZOOM_HOSTTEST
/* #35: Save/restore Halo's screen bounds (0x2FC6F4), window rect (0x2FEBBC), and title-safe rect
 * (0x2FEBC4) to exact stock 640x480 values ({0,0,480,640} and 3/40 inset {36,48,444,592}) while
 * rendering sniper HUD ticks & zoom numbers into the 4:3 pillarbox viewport_sniper (xoff, 0, uiw, H).
 * Without resetting 0x2FEBC4, q_calculate_screen_position (0x0E07A0) reads 720p's (96,54) safe
 * margins inside 640x480 bounds, shifting ticks/numbers right by +72px and down by +27px. */
static u32 g_zhud_saved[6];
static u32 g_zhud_depth; /* reentrancy: only the outermost push/pop saves/restores */

void zoom_hud_push(void)
{
    if (g_zhud_depth++ != 0u) return;
    volatile u32 *sb = (volatile u32 *)0x2FC6F4u;
    volatile u32 *wr = (volatile u32 *)0x2FEBBCu;
    g_zhud_saved[0] = sb[0]; g_zhud_saved[1] = sb[1];
    g_zhud_saved[2] = wr[0]; g_zhud_saved[3] = wr[1];
    g_zhud_saved[4] = wr[2]; g_zhud_saved[5] = wr[3];
    sb[0] = 0x00000000u; sb[1] = 0x028001E0u; /* {y0=0,  x0=0,  y1=480, x1=640} */
    wr[0] = 0x00000000u; wr[1] = 0x028001E0u; /* window_rect 640x480 */
    wr[2] = 0x00300024u; wr[3] = 0x025001BCu; /* safe_rect 3/40 inset {y0=36, x0=48, y1=444, x1=592} */
}

void zoom_hud_pop(void)
{
    if (g_zhud_depth == 0u || --g_zhud_depth != 0u) return;
    volatile u32 *sb = (volatile u32 *)0x2FC6F4u;
    volatile u32 *wr = (volatile u32 *)0x2FEBBCu;
    sb[0] = g_zhud_saved[0]; sb[1] = g_zhud_saved[1];
    wr[0] = g_zhud_saved[2]; wr[1] = g_zhud_saved[3];
    wr[2] = g_zhud_saved[4]; wr[3] = g_zhud_saved[5];
}

void GC_FAST zoom_scale_c(float *rows)
{
    float kx, ky, xc, yc;
    volatile const s16 *b = (volatile const s16 *)0x2FC6F4;   /* y0, x0, y1, x1 */
    zoom_compute_mask_scale(g_res_cur, g_res_W, g_res_H, g_res_physW, g_res_physH, g_ana_ik, &kx, &ky);
    if (fbits_m(&kx) == 0x3F800000u && fbits_m(&ky) == 0x3F800000u) return;
    xc = (float)((s32)b[1] + (s32)b[3]) * 0.5f;
    yc = (float)((s32)b[0] + (s32)b[2]) * 0.5f;
    {
        static const u8 boff[3] = { 0x08u, 0x28u, 0x34u };   /* stage 0/1/2 bitmap pointers in param_1 */
        const u8 *p1 = (const u8 *)g_zoom_param1;
        u8 m[4], lin[3];
        u32 s;
        for (s = 0u; s < 4u; s++) m[s] = g_zoom_mask[s];
        for (s = 0u; s < 3u; s++) {
            const u8 *bmp = 0;
            lin[s] = 0u;
            if (p1 && m[s]) bmp = (const u8 *)(*(const u32 *)(p1 + boff[s]));   /* ungated by the cutscene flag: weapon zoom binds stages 1/2 too */
            if (bmp && (bmp[0x0E] & 0x10u)) lin[s] = 1u;
        }
        zoom_mark_linear_masks(m, rows, lin, (float)b[1], (float)b[0]);
        zoom_apply_mask_rows(rows, m, xc, yc, kx, ky);
    }
}

/* #55 Wave 1A: retired src/asm/48_alpha_test.asm and src/asm/50_zoom.asm trampolines.
 * Module-scope asm emits identical PIII instructions without --cov-branch instrumentation. */
__asm__(".text\n"
        ".globl at_flush\n"
        "at_flush:\n"
        "    call 0x187330\n"
        "    pushal\n"
        "    xorl %ecx, %ecx\n"
        "    jmp  1f\n"
        ".globl at_restore\n"
        "at_restore:\n"
        "    call 0x187330\n"
        "    pushal\n"
        "    movl $1, %ecx\n"
        "1:  call at_hook_c\n"
        "    popal\n"
        "    ret\n"
        ".globl zoom_vsc_hook\n"
        "zoom_vsc_hook:\n"
        "    pushal\n"
        "    movl 40(%esp), %ecx\n"
        "    call zoom_scale_c\n"
        "    popal\n"
        "    movl $0, g_zoom_mask\n"
        "    jmp  0x183F90\n"
        ".globl zoom_mask_bind1\n"
        "zoom_mask_bind1:\n"
        "    movb $1, g_zoom_mask\n"
        "    jmp  0x080250\n"
        ".globl zoom_mask_bind2\n"
        "zoom_mask_bind2:\n"
        "    movb $1, g_zoom_mask\n"
        "    jmp  0x181950\n"
        ".globl zoom_mask_bind3\n"
        "zoom_mask_bind3:\n"
        "    movb $1, g_zoom_mask+1\n"
        "    jmp  0x181950\n"
        ".globl zoom_mask_bind4\n"
        "zoom_mask_bind4:\n"
        "    movb $1, g_zoom_mask+2\n"
        "    jmp  0x181950\n");

#pragma GCC pop_options
#endif /* !H7_ZOOM_HOSTTEST */
