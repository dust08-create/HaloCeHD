/* gpu_res.c - resolution-switch state, the screen-alias sync and the loading-screen override (gpu module; #included by occ.c after fb_pool.c).
 * Ported from 51_fb_pool.asm and the data blocks of 30_res_modes.asm / 34_msaa_resolve.asm (#397, D-arch-118). C owns the storage; the asm
 * keeps `equ` aliases in 51_fb_pool.asm (the #370 pattern) while asm code still reads and writes it.
 * Integer-only (no SSE / MMX): sync_screen_alias is called from the present hook like the asm routine it replaces (eax / ecx / edx change);
 * loading_tick / loading_present are called through register-preserving stubs in 51_fb_pool.asm, which also make the two asm calls
 * (bc_add, res_request_for_map) their results ask for. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")

#define RES_BOOT_MODE  3u                /* 720P */

u32 g_res_cur = RES_BOOT_MODE;           /* the resolution mode in force */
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
    volatile u32 *const alias = (volatile u32 *)0x2E359C;     /* two descriptor pointers (frame parity) */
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

#pragma GCC pop_options
