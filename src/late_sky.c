/* late_sky.c - #1192: late skybox rendering with NV2A Early-Z rejection (module: fx).
 *
 * #included at the tail of src/occ_hyb.c (all flavours).
 * Pure integer / no-SSE / no-MMX (safe to call from ASM hooks without occ_xsave/occ_xrest).
 *
 * Stock render_window (0x05D410) draws the skybox (0x17FCC0) EARLY before any opaque world
 * geometry, disabling Z-test (ZENABLE=0 at 0x066890, 0x06F8B0, 0x070314), so NV2A shades
 * every multi-layer sky pixel even where opaque terrain/cliffs/vehicles/weapon cover it.
 *
 * Lossless two-phase reordering (#1192):
 *   Phase 1 (at gm_sky 0x05D4DE, before lights_visibility_update 0x092890):
 *     - When gated ON (g_late_sky != 0, [0x2FEDC9] sky visible, [0x2FC6C0] == 0 not mirror,
 *       [0x2E3198] == 0 no Bink video): run 0x17FCC0 with g_late_sky_mode = LSKY_DEFER (1).
 *     - 0x17FCC0 advances sky animations once and submits sky lights via 0x091BE0 into
 *       0x2FC52C/0x2FC66C for 0x092890, then sky_draw_hook (@0x18014D) defers 0x0A26B0.
 *   Phase 2 (at gm_bsp1e 0x05D4FC, after opaque OBJ 0x05B760 + BSP1 0x054740, strictly
 *     before lens_flares_issue_tests 0x060560, gm_trs 0x05D787, weather/particles 0x10C300,
 *     gm_tr1 0x05E270, water 0x054C10, gm_tr2, fog 0x073FD0, camo, and sun_glow 0x0606B0):
 *     - Temporarily saves & zeroes render_dt ([0x2FEB8C] = 0.0f) and saturates sky-light
 *       count ([0x2FC66C] = 8) so 0x17FCC0 builds identical node matrices with zero duplicate
 *       animation advance or light submission.
 *     - Sets g_late_sky_mode = LSKY_DRAW (2): sky_draw_hook forces Z_clip == W_clip
 *       (Row 2 = Row 3 in programmable VS constants c-96..c-93 via 0x183F90, and in-place
 *       inside vsm_hook_c for 0x066889's 0x07E2F0 sky-range upload) so every skybox vertex
 *       produces bit-exact Z_ndc = Z_clip / W_clip == 1.0f (0x00FFFFFF; NV2A programmable VS
 *       ignores D3DDevice_SetViewport MinZ/MaxZ). The 3 sky ZEnable hooks (0x066891,
 *       0x06F8B1, 0x070315) set ZENABLE=TRUE, ZWRITEENABLE=FALSE, ZFUNC=LESSEQUAL (0x203).
 *     - Untouched background pixels hold Clear Z=1.0f (0x00FFFFFF); opaque world pixels hold
 *       Z<1.0f (even distant cliffs/boulders/trees) and are rejected by NV2A Early-Z/Z-cull
 *       before pixel shading, preserving depth intact.
 *     - Restores exact c-96..c-89 view constants, [0x2FEB8C], [0x2FC66C], [0x1F99CF], [0x2E352A].
 */
#ifndef H7_LATE_SKY_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define LSKY_STD                  __attribute__((stdcall))
#define LSKY_SKY_ON               (*(volatile const u8 *)0x2FEDC9u)
#define LSKY_IS_MIRROR            (*(volatile const u16 *)0x2FC6C0u)
#define LSKY_BINK_HANDLE          (*(volatile const u32 *)0x2E3198u)
#define LSKY_RENDER_DT_U32        (*(volatile u32 *)0x2FEB8Cu)
#define LSKY_LIGHT_COUNT          (*(volatile s16 *)0x2FC66Cu)
#define LSKY_FLAG_1F99CF          (*(volatile u8 *)0x1F99CFu)
#define LSKY_FLAG_2E352A          (*(volatile u8 *)0x2E352Au)
#define LSKY_VSM_SRC              ((const u32 *)&g_vsm[0][0])
#define LSKY_SET_VSC(rows)        ((void (LSKY_STD *)(s32, const u32 *, u32))0x183F90u)(-96, (rows), 8u)
#endif

enum {
    LSKY_STOCK = 0u,
    LSKY_DEFER = 1u,
    LSKY_DRAW  = 2u
};

#define LSKY_LIGHT_CAP      ((s16)8)

/* Runtime A/B toggle: 1 = late skybox w/ NV2A Early-Z (default), 0 = stock early skybox. */
u8  g_late_sky = 1u;
u8  g_lsky_seam_clear = 1u; /* #1287 Option B: stencil bit 0x80 sky mark + Z==1.0 & stencil==0 seam-only clear */
u8  g_late_sky_mode;
u8  g_late_sky_pend;
u8  g_late_sky_drawn; /* #1287 B2: 1 iff Phase 1 actually deferred a 0xA26B0 skybox draw */

/* Lightweight telemetry counters (readable via xbx peek / hosttest). */
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
u32 g_lsky_deferred;
u32 g_lsky_drawn;
u32 g_lsky_bypassed;
#endif

static u32 lsky_saved_dt;
static s16 lsky_saved_lcnt;
static u8  lsky_saved_1f99cf;
static u8  lsky_saved_2e352a;
static u8  lsky_z_pushed;
static u32 lsky_saved_vsm[32];
#ifndef H7_LATE_SKY_HOSTTEST
static struct gpu_ctx lsky_ctx;
#endif

static inline u32 late_sky_gate_eval(u8 enable, u8 sky_on, u16 is_mirror, u32 bink_handle)
{
    if (!enable) return 0u;
    if (!sky_on) return 0u;
    if (is_mirror != 0u) return 0u;
    if (bink_handle != 0u) return 0u;
    return 1u;
}

/* Force Z_clip == W_clip (exact Z_ndc = 1.0f = 0xFFFFFF) in programmable VS constants c-96..c-93. */
void late_sky_clamp_vsm(u32 *rows)
{
    rows[8]  = rows[12];
    rows[9]  = rows[13];
    rows[10] = rows[14];
    rows[11] = rows[15];
}

void late_sky_on_wb(void)
{
    g_late_sky_pend  = 0u;
    g_late_sky_drawn = 0u;
    g_late_sky_mode  = LSKY_STOCK;
    lsky_z_pushed    = 0u;
}

void late_sky_begin_early(void)
{
    if (late_sky_gate_eval(g_late_sky, LSKY_SKY_ON, LSKY_IS_MIRROR, LSKY_BINK_HANDLE)) {
        g_late_sky_mode = LSKY_DEFER;
        g_late_sky_pend = 1u;
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
        g_lsky_deferred++;
#endif
    } else {
        g_late_sky_mode = LSKY_STOCK;
        g_late_sky_pend = 0u;
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
        g_lsky_bypassed++;
#endif
    }
}

void late_sky_end_early(void)
{
    g_late_sky_mode = LSKY_STOCK;
}

u32 late_sky_begin_late(void)
{
    if (!g_late_sky_pend) return 0u;
    g_late_sky_pend    = 0u;
    lsky_saved_dt      = LSKY_RENDER_DT_U32;
    lsky_saved_lcnt    = LSKY_LIGHT_COUNT;
    lsky_saved_1f99cf  = LSKY_FLAG_1F99CF;
    lsky_saved_2e352a  = LSKY_FLAG_2E352A;
    LSKY_RENDER_DT_U32 = 0u;              /* 0.0f: keep sky animation timers identical to Phase 1 */
    LSKY_LIGHT_COUNT   = LSKY_LIGHT_CAP;  /* 0x091BE0 early-returns when count >= 8 (no dup lights) */
    g_late_sky_mode    = LSKY_DRAW;
#ifndef H7_LATE_SKY_HOSTTEST
    gpu_ctx_save(&lsky_ctx);              /* #1287: isolate 0x17FCC0 sky PS/VS/combiner/RS mutations from 0x05E270 */
    if (g_lsky_seam_clear && !(*(const volatile u8 *)0x002E4068u)) {
        static const u32 s_mark[8][2] = {
            { TF_RS_SEN, 1u }, { 0x7Du, 0x1E00u }, { 68u, 0x1E00u }, { 69u, 0x1E01u },
            { 70u, 0x207u },   { 71u, 0x80u },     { 72u, 0x80u },   { 73u, 0x80u }
        };
        u32 k;
        *(volatile u16 *)0x001FB608u = 0u; /* keep stock rasterizer_set_stencil_mode(0) a no-op during sky */
        for (k = 0u; k < 8u; k++) GC_SETRS(s_mark[k][0], s_mark[k][1]);
    }
#endif
    return 1u;
}

void late_sky_end_late(void)
{
    g_late_sky_mode    = LSKY_STOCK;
    LSKY_RENDER_DT_U32 = lsky_saved_dt;
    LSKY_LIGHT_COUNT   = lsky_saved_lcnt;
    LSKY_FLAG_1F99CF   = lsky_saved_1f99cf;
    LSKY_FLAG_2E352A   = lsky_saved_2e352a;
#ifndef H7_LATE_SKY_HOSTTEST
    gpu_ctx_restore(&lsky_ctx);
    GC_SETTEXTURE(1u, 0u);
    GC_SETTEXTURE(2u, 0u);
    GC_SETTEXTURE(3u, 0u);
    GC_SETRS(TF_RS_ZWRITE, 1u);
    GC_SETRS(TF_RS_ZFUNC, 0x203u);
    if (g_lsky_seam_clear && !(*(const volatile u8 *)0x002E4068u)) {
        GC_SETRS(TF_RS_SEN, 0u);
    }
    GC_SETRS(73u, 0xFFu);
    *(volatile u16 *)0x001FB608u = 0xFFFFu; /* force next stock stencil/RS mode change to re-emit cleanly */
    ((void (LSKY_STD *)(u32, u32))0x0007E2F0u)(0u, 0u); /* re-upload clean VS view constants c-96..-89 */
#endif
#if defined(TELEM) || defined(H7_LATE_SKY_HOSTTEST)
    g_lsky_drawn++;
#endif
}

void late_sky_vp_push(void)
{
    u32 sky_vsm[32];
    u32 i;
    if (lsky_z_pushed) return;
    for (i = 0u; i < 32u; i++) {
        u32 w = LSKY_VSM_SRC[i];
        lsky_saved_vsm[i] = w;
        sky_vsm[i] = w;
    }
    late_sky_clamp_vsm(sky_vsm);
    lsky_z_pushed = 1u;
    LSKY_SET_VSC(sky_vsm);
}

void late_sky_vp_pop(void)
{
    if (!lsky_z_pushed) return;
    lsky_z_pushed = 0u;
    LSKY_SET_VSC(lsky_saved_vsm);
}

#ifndef H7_LATE_SKY_HOSTTEST
/* #1287 Option B: single oversized screen-space triangle at Z=1.0f with ZFUNC=EQUAL
 * and STENCILFUNC=EQUAL(0, mask 0x80). NV2A Early-Z rejects terrain (Z<1.0) and
 * Early-Stencil rejects drawn skybox (stencil&0x80==0x80), shading only uncovered
 * ~0.01% skybox seam pixels with Halo's clear color (gown_clr_color). */
void late_sky_seam_clear(void)
{
    static struct tfps ps;
    static const u32 rs[17][2] = {
        { TF_RS_FOG, 0u }, { TF_RS_CULL, 0u }, { TF_RS_SCULL, 0u },
        { TF_RS_ABLEND, 0u }, { TF_RS_ATEST, 0u }, { TF_RS_ZEN, 1u }, { TF_RS_ZWRITE, 0u },
        { TF_RS_ZFUNC, 0x202u }, { TF_RS_CWRITE, TF_CW_RGB },
        { TF_RS_SEN, 1u }, { 0x7Du, 0x1E00u }, { 68u, 0x1E00u }, { 69u, 0x1E00u },
        { 70u, 0x202u }, { 71u, 0u }, { 72u, 0x80u }, { 73u, 0u }
    };
    u32 k;
    if (!g_lsky_seam_clear || !GC_D(0x40C) || (*(const volatile u8 *)0x002E4068u)) return;
    gown_begin(GOR_CLRFIX);
    gpu_ctx_save(&tf_ctx);
    ps.cnt = TF_CNT(1u);
    ps.fabcd = TF_IN(TF_ZERO, TF_ZERO, TF_ZERO, TF_C0);
    ps.fefg = TF_IN(TF_ZERO, TF_ZERO, TF_ONE, 0u);
    ps.fc0 = gown_clr_color;
    gpu_ps_program((u32 *)&ps);
    for (k = 0u; k < 17u; k++) GC_SETRS(rs[k][0], rs[k][1]);
    GC_SETVS(0x004u);                                             /* D3DFVF_XYZRHW */
    ((void (LSKY_STD *)(u32))0x1846C0u)(5u);                      /* Begin(D3DPT_TRIANGLELIST) */
    ((void (LSKY_STD *)(s32, u32, u32, u32, u32))0x184580u)(-1, 0u, 0u, 0x3F800000u, 0x3F800000u);
    ((void (LSKY_STD *)(s32, u32, u32, u32, u32))0x184580u)(-1, 0x45800000u, 0u, 0x3F800000u, 0x3F800000u);
    ((void (LSKY_STD *)(s32, u32, u32, u32, u32))0x184580u)(-1, 0u, 0x45800000u, 0x3F800000u, 0x3F800000u);
    ((void (LSKY_STD *)(void))0x184700u)();                       /* End() */
    gpu_ctx_restore(&tf_ctx);
    GC_SETRS(73u, 0xFFu);
    gown_end(GOR_CLRFIX, GO_PS | GO_VS | GO_RS | GO_KEEPRT);
}

/* #55 Wave 2A: retired src/asm/46_sky.asm trampolines into owning late_sky.c. */
__asm__(".text\n"
        ".globl sky_draw_hook\n"
        "sky_draw_hook:\n"
        "    cmpb $1, g_late_sky_mode\n"
        "    je   3f\n"
        "    cmpb $2, g_late_sky_mode\n"
        "    jne  2f\n"
        "    pushal\n"
        "    call late_sky_vp_push\n"
        "    popal\n"
        "    .rept 11\n"
        "    pushl 44(%esp)\n"
        "    .endr\n"
        "    call 0x0A26B0\n"
        "    pushal\n"
        "    call late_sky_vp_pop\n"
        "    popal\n"
        "    ret  $0x2C\n"
        "2:  jmp  0x0A26B0\n"
        "3:  movb $1, g_late_sky_drawn\n"
        "    ret  $0x2C\n"
        ".globl late_sky_draw\n"
        "late_sky_draw:\n"
        "    cmpb $0, g_late_sky_drawn\n"
        "    je   5f\n"
        "    pushal\n"
        "    call late_sky_begin_late\n"
        "    testl %eax, %eax\n"
        "    jz   4f\n"
        "    call 0x17FCC0\n"
        "    call late_sky_end_late\n"
        "    call late_sky_seam_clear\n"
        "4:  popal\n"
        "5:  ret\n"
        ".globl sky_zenable_hook\n"
        "sky_zenable_hook:\n"
        "    cmpb $2, g_late_sky_mode\n"
        "    jne  6f\n"
        "    pushl $1\n"
        "    call 0x182D50\n"
        "    xorl %edx, %edx\n"
        "    movl $0x4035C, %ecx\n"
        "    movl %edx, 0x18F480\n"
        "    call 0x1820A0\n"
        "    movl $0x203, %edx\n"
        "    movl $0x40354, %ecx\n"
        "    movl %edx, 0x18F464\n"
        "    call 0x1820A0\n"
        "    ret  $4\n"
        "6:  jmp  0x182D50\n");

#pragma GCC pop_options
#endif
