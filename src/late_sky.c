/* late_sky.c - #1192: late skybox rendering with NV2A Early-Z rejection (module: fx).
 *
 * #included at the tail of src/occ_hyb.c (after gp_gate is defined, all flavours).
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
 *     - Sets g_late_sky_mode = LSKY_DRAW (2): sky_draw_hook clamps D3D viewport MinZ=MaxZ=1.0f
 *       via D3DDevice_SetViewport (0x1817F0) around 0x0A26B0 (while pausing OCC_HYB preemption
 *       via gp_gate.in_preempt so preemption cannot restore [0,1] mid-sky), and the 3 sky
 *       ZEnable hooks (0x066891, 0x06F8B1, 0x070315) set ZENABLE=TRUE, ZWRITEENABLE=FALSE,
 *       ZFUNC=LESSEQUAL (0x203) instead of ZENABLE=FALSE.
 *     - Untouched background pixels hold Clear Z=1.0f (0x00FFFFFF); opaque pixels hold Z<1.0f
 *       and are rejected by NV2A Early-Z/Z-cull before pixel shading, preserving depth intact.
 *     - Restores exact viewport, scissors, [0x2FEB8C], [0x2FC66C], [0x1F99CF], [0x2E352A].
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
#define LSKY_D3D_DEV_PTR          (*(volatile const u32 *)0x192390u)
#define LSKY_SET_VIEWPORT(vp)     ((void (LSKY_STD *)(const u32 *))0x1817F0u)(vp)
#define LSKY_DEV_VP_READ(dev, i)  (((volatile const u32 *)(uintptr_t)(dev))[(0xB00u >> 2) + (i)])
#endif

enum {
    LSKY_STOCK = 0u,
    LSKY_DEFER = 1u,
    LSKY_DRAW  = 2u
};

#define LSKY_FLOAT_ONE_BITS 0x3F800000u
#define LSKY_LIGHT_CAP      ((s16)8)

/* Runtime A/B toggle: 1 = late skybox w/ NV2A Early-Z (default), 0 = stock early skybox. */
u8  g_late_sky = 1u;
u8  g_late_sky_mode;
u8  g_late_sky_pend;

/* Lightweight telemetry counters (readable via xbx peek). */
u32 g_lsky_deferred;
u32 g_lsky_drawn;
u32 g_lsky_bypassed;

static u32 lsky_saved_dt;
static s16 lsky_saved_lcnt;
static u8  lsky_saved_1f99cf;
static u8  lsky_saved_2e352a;
static u8  lsky_vp_pushed;
static u32 lsky_saved_vp[6];

static inline u32 late_sky_gate_eval(u8 enable, u8 sky_on, u16 is_mirror, u32 bink_handle)
{
    if (!enable) return 0u;
    if (!sky_on) return 0u;
    if (is_mirror != 0u) return 0u;
    if (bink_handle != 0u) return 0u;
    return 1u;
}

void late_sky_on_wb(void)
{
    g_late_sky_pend = 0u;
    g_late_sky_mode = LSKY_STOCK;
    lsky_vp_pushed  = 0u;
}

void late_sky_begin_early(void)
{
    if (late_sky_gate_eval(g_late_sky, LSKY_SKY_ON, LSKY_IS_MIRROR, LSKY_BINK_HANDLE)) {
        g_late_sky_mode = LSKY_DEFER;
        g_late_sky_pend = 1u;
        g_lsky_deferred++;
    } else {
        g_late_sky_mode = LSKY_STOCK;
        g_late_sky_pend = 0u;
        g_lsky_bypassed++;
    }
}

void late_sky_end_early(void)
{
    g_late_sky_mode = LSKY_STOCK;
}

u32 late_sky_begin_late(void)
{
    if (!g_late_sky_pend) return 0u;
    g_late_sky_pend = 0u;
    if (!late_sky_gate_eval(g_late_sky, LSKY_SKY_ON, LSKY_IS_MIRROR, LSKY_BINK_HANDLE)) {
        g_late_sky_mode = LSKY_STOCK;
        return 0u;
    }
    lsky_saved_dt      = LSKY_RENDER_DT_U32;
    lsky_saved_lcnt    = LSKY_LIGHT_COUNT;
    lsky_saved_1f99cf  = LSKY_FLAG_1F99CF;
    lsky_saved_2e352a  = LSKY_FLAG_2E352A;
    LSKY_RENDER_DT_U32 = 0u;              /* 0.0f: keep sky animation timers identical to Phase 1 */
    LSKY_LIGHT_COUNT   = LSKY_LIGHT_CAP;  /* 0x091BE0 early-returns when count >= 8 (no dup lights) */
    g_late_sky_mode    = LSKY_DRAW;
    return 1u;
}

void late_sky_end_late(void)
{
    g_late_sky_mode    = LSKY_STOCK;
    LSKY_RENDER_DT_U32 = lsky_saved_dt;
    LSKY_LIGHT_COUNT   = lsky_saved_lcnt;
    LSKY_FLAG_1F99CF   = lsky_saved_1f99cf;
    LSKY_FLAG_2E352A   = lsky_saved_2e352a;
    g_lsky_drawn++;
}

void late_sky_vp_push(void)
{
    u32 dev = LSKY_D3D_DEV_PTR;
    u32 vp_sky[6];
    u32 i;
    if (!dev || lsky_vp_pushed) return;
    for (i = 0u; i < 6u; i++) lsky_saved_vp[i] = LSKY_DEV_VP_READ(dev, i);
    for (i = 0u; i < 4u; i++) vp_sky[i] = lsky_saved_vp[i];
    vp_sky[4] = LSKY_FLOAT_ONE_BITS;      /* MinZ = 1.0f */
    vp_sky[5] = LSKY_FLOAT_ONE_BITS;      /* MaxZ = 1.0f */
    lsky_vp_pushed = 1u;
#ifdef OCC_HYB
    gp_gate.in_preempt++;
#endif
    LSKY_SET_VIEWPORT(vp_sky);
}

void late_sky_vp_pop(void)
{
    if (!lsky_vp_pushed) return;
    lsky_vp_pushed = 0u;
    LSKY_SET_VIEWPORT(lsky_saved_vp);
#ifdef OCC_HYB
    if (gp_gate.in_preempt > 0u) gp_gate.in_preempt--;
#endif
}

#ifndef H7_LATE_SKY_HOSTTEST
#pragma GCC pop_options
#endif
