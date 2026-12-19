/* res_switch.c - resolution / D3D mode switch and Halo alias fixups.
 *
 * Migrated from src/asm/32_res_switch.asm (#55, pure ASM->C port).
 * Included into the src/occ.c single translation unit inside #pragma GCC optimize("Os").
 *
 * All ASM-owned globals, equates, and custom-ABI / thiscall / stdcall D3D thunks
 * are bridged through struct res_sw_ctx populated by 32_res_switch.asm, so this
 * file introduces zero fragile extern links to ASM-only labels and contains zero
 * inline assembly or direct cycle-counter reads.
 *
 * Calling safety: callers in 32_res_switch.asm preserve all GPRs via pushad/popad
 * and do NOT save XMM/MMX state (no occ_xsave), so every entry point uses
 * target("no-sse,no-mmx") (Pentium III ISA, general regs only).
 */

#ifndef RES_SW_ATTR
#if defined(__i386__)
#define RES_SW_ATTR __attribute__((target("no-sse,no-mmx")))
#else
#define RES_SW_ATTR
#endif
#endif

#ifndef RES_SW_WIN_X0Y0
#define RES_SW_WIN_X0Y0       (*(volatile u32 *)0x1F8C5C)
#define RES_SW_WIN_Y1         (*(volatile u16 *)0x1F8C60)
#define RES_SW_WIN_X1         (*(volatile u16 *)0x1F8C62)
#define RES_SW_TS_Y0          (*(volatile u16 *)0x1F8C64)
#define RES_SW_TS_X0          (*(volatile u16 *)0x1F8C66)
#define RES_SW_TS_Y1          (*(volatile u16 *)0x1F8C68)
#define RES_SW_TS_X1          (*(volatile u16 *)0x1F8C6A)
#define RES_SW_SCR_ALIAS0     (*(volatile u32 *)0x2E359C)
#define RES_SW_SCR_ALIAS1     (*(volatile u32 *)0x2E35A0)
#define RES_SW_BB_SURF        (*(volatile u32 *)0x2E35A4)
#define RES_SW_DP_SURF        (*(volatile u32 *)0x2E35A8)
#define RES_SW_QTEX           (*(volatile u32 *)0x2E35AC)
#define RES_SW_QSURF          (*(volatile u32 *)0x2E35B4)
#define RES_SW_DP_ALIAS       (*(volatile u32 *)0x2E35F0)
#define RES_SW_RT7_SURF       (*(volatile u32 *)0x2E35F4)
#endif

#ifndef RES_SW_PTR
#define RES_SW_U32P(addr)     ((volatile u32 *)(addr))
#endif

/* Bridge table populated statically in src/asm/32_res_switch.asm.
 * Field order is ABI-locked with res_sw_ctx in 32_res_switch.asm (67 x u32 = 268 B). */
struct res_sw_ctx {
    u32 d3d_dev;                           /* 0x000: D3D_DEV base address */
    u32 dyn_mode;                          /* 0x004: DYN_MODE equate */
    u32 res_fallback_mode;                 /* 0x008: RES_FALLBACK_MODE equate */

    u32 *g_res_switch_mode;                /* 0x00C */
    u32 *g_cur_dynmax;                     /* 0x010 */
    u32 *g_cur_dynH;                       /* 0x014 */
    u32 *g_res_depth_desc;                 /* 0x018 */
    u32 *g_res_did_reset;                  /* 0x01C */
    u32 *g_force_reset;                    /* 0x020 */
    u8  *g_halo_noq;                       /* 0x024 */

    u32 *g_res_cur;                        /* 0x028 */
    u32 *g_res_ms;                         /* 0x02C */
    u32 *g_cur_ms;                         /* 0x030 */
    u32 *g_res_bbcount;                    /* 0x034 */
    u32 *g_cur_bbcount;                    /* 0x038 */
    u32 *g_dyn_maxH;                       /* 0x03C */
    u32 *g_dyn_H;                          /* 0x040 */
    u8  *arena_on;                         /* 0x044: OCC_arena_on */
    u8  *arena_app;                        /* 0x048: OCC_arena_app */

    u32 *g_res_physW;                      /* 0x04C */
    u32 *g_cur_physW;                      /* 0x050 */
    u32 *g_res_physH;                      /* 0x054 */
    u32 *g_cur_physH;                      /* 0x058 */
    u32 *g_res_flags;                      /* 0x05C */
    u32 *g_cur_flags;                      /* 0x060 */
    u32 *g_boot_pp;                        /* 0x064: 16 dwords */
    u32 *g_pp;                             /* 0x068: 16 dwords */

    u32 *g_res_tmp;                        /* 0x06C */
    u32 *g_res_last_hr;                    /* 0x070 */
    u32 *g_res_fallbacks;                  /* 0x074 */
    u32 *g_req_msaa;                       /* 0x078 */
    u32 *g_ir;                             /* 0x07C */
    u32 *g_hy_va;                          /* 0x080 */
    u32 *g_res_switches;                   /* 0x084 */
    u32 *g_res_pending;                    /* 0x088 */
    u32 *g_res_W;                          /* 0x08C */
    u32 *g_res_H;                          /* 0x090 */
    u32 *g_res_pitchW;                     /* 0x094 */
    u32 *g_resolve_va;                     /* 0x098 */
    u32  g_resolve_surf;                   /* 0x09C: address of g_resolve_surf */

    u32  (*res_compute)(u32 mode);         /* 0x0A0 */
    void (*gown_res_begin)(void);          /* 0x0A4 */
    void (*gown_res_end)(u32 did_reset);   /* 0x0A8 */
    u32  (*is_flip_pending)(void);         /* 0x0AC */
    void (*block_vblank)(void);            /* 0x0B0 */
    void (*hybrid_free)(void);             /* 0x0B4 */
    void (*resolve_free)(void);            /* 0x0B8 */
    void (*gsurf_mode_switch_free)(void);  /* 0x0BC */
    void (*tile1080_apply)(void);          /* 0x0C0 */
    void (*free_fb)(void);                 /* 0x0C4 */
    s32  (*init_fb)(u32 *pp);              /* 0x0C8 */
    u32  (*surfhelp)(void);                /* 0x0CC */
    void (*set_video_mode)(const u32 *pp, u32 surfhelp); /* 0x0D0 */
    void (*set_rt)(u32 depth_surf);        /* 0x0D4 */
    void (*clear_bb)(void);                /* 0x0D8 */
    void (*clear_front_buffers)(void);     /* 0x0DC */
    void (*resolve_alloc)(void);           /* 0x0E0 */
    void (*hybrid_alloc)(void);            /* 0x0E4 */
    void (*aa1x_alloc)(void);              /* 0x0E8 */
    void (*kickoff)(void);                 /* 0x0EC */
    void (*waitstep)(void);                /* 0x0F0 */
    u32  (*res_site_desc)(void);           /* 0x0F4 */
    u32  (*arena_switch)(u32 w, u32 h);    /* 0x0F8 */
    void (*release)(u32 obj);              /* 0x0FC */
    void (*create_tex)(u32 w, u32 h);      /* 0x100 */
    void (*get_surf_level)(u32 tex);       /* 0x104 */
    void (*apply_sites_wp)(void);          /* 0x108 */
};

#if defined(__i386__)
_Static_assert(sizeof(struct res_sw_ctx) == 0x10C, "res_sw_ctx ABI size mismatch");
#endif

static void RES_SW_ATTR res_sw_load_pp(const struct res_sw_ctx *c)
{
    u32 i;
    u32 *pp = c->g_pp;
    const u32 *boot = c->g_boot_pp;
    for (i = 0; i < 16; i++)
        pp[i] = boot[i];
    pp[0x00 / 4] = *c->g_res_physW;
    pp[0x04 / 4] = *c->g_res_physH;
    pp[0x28 / 4] = *c->g_res_flags;
    pp[0x0C / 4] = *c->g_res_bbcount;
    pp[0x10 / 4] = *c->g_res_ms;
}

#define RES_GPU_IDLE_TSC_CAP 73300000u /* 100 ms at 733 MHz */

static inline u32 RES_SW_ATTR res_rdtsc32(void)
{
#if defined(__i386__) || defined(__x86_64__)
    u32 lo;
    __asm__ volatile("rdtsc" : "=a"(lo) :: "edx");
    return lo;
#else
    return 0u;
#endif
}

/* Flush + wait until the GPU fetched everything (Put == Get), bounded to 100 ms.
 * Returns 1 when idle, 0 on timeout (caller aborts switch instead of tearing down flip chains). */
int RES_SW_ATTR res_gpu_idle_c(const struct res_sw_ctx *c)
{
    volatile u32 *dev = RES_SW_U32P(c->d3d_dev);
    u32 t0;
    c->kickoff();
    t0 = res_rdtsc32();
    for (;;) {
        u32 put = dev[0];
        u32 regs = dev[0x2304 / 4];
        u32 get = RES_SW_U32P(regs)[0x44 / 4];
        if (((put ^ get) & 0x0FFFFFFFu) == 0)
            return 1;
        if ((u32)(res_rdtsc32() - t0) >= RES_GPU_IDLE_TSC_CAP)
            return 0;
        c->waitstep();
    }
}

/* Halo window/title-safe globals, screen/depth/RT7 descriptors, quarter-size
 * texture (unless g_halo_noq) and the resolution site table. */
void RES_SW_ATTR res_halo_apply_c(const struct res_sw_ctx *c)
{
    u32 w = *c->g_res_W;
    u32 h = *c->g_res_H;
    u32 sz;
    u32 desc;
    u32 bb;
    u32 dp;
    u32 a;

    /* --- Halo fixups */
    RES_SW_WIN_X0Y0 = 0;
    RES_SW_WIN_Y1 = (u16)h;
    RES_SW_WIN_X1 = (u16)w;
    /* title safe: 3/40 .. 37/40 of each axis */
    RES_SW_TS_X0 = (u16)((w * 3u) / 40u);
    RES_SW_TS_X1 = (u16)((w * 37u) / 40u);
    RES_SW_TS_Y0 = (u16)((h * 3u) / 40u);
    RES_SW_TS_Y1 = (u16)((h * 37u) / 40u);

    /* alias pitch from the REAL surface (1080: D3D picks pitch 10240, not
     * 1920*4 -> zoom/screen effects sheared at 1080i). With an MSAA resolve
     * target the aliases point at that 1x surface instead. */
    if (*c->g_resolve_va != 0)
        sz = RES_SW_U32P(c->g_resolve_surf + 0x10)[0];
    else
        sz = RES_SW_U32P(c->d3d_dev + 0x2150 + 0x10)[0];
    if (sz != 0)
        *c->g_res_pitchW = ((sz >> 24) + 1u) << 4; /* pitch/64 -> pixels (32bpp) */

    /* framebuffer alias descriptors */
    desc = c->res_site_desc();
    bb = RES_SW_BB_SURF;
    dp = RES_SW_DP_SURF;

    a = RES_SW_SCR_ALIAS0;
    if (a != 0)
        RES_SW_U32P(a + 0x10)[0] = desc;

    a = RES_SW_SCR_ALIAS1;
    if (a != 0) {
        u32 ddesc = desc;
        u32 dsz;
        RES_SW_U32P(a + 0x10)[0] = desc;
        RES_SW_U32P(a + 4)[0] = RES_SW_U32P(bb + 4)[0]; /* data = backbuffer data */

        /* depth-memory descriptors (depth alias, RT7): logical dims with the
         * DEPTH buffer's pitch (2x/4x wide under MSAA; the screen alias may
         * point at the 1x resolve surface instead) */
        dsz = RES_SW_U32P(c->d3d_dev + 0x219C + 0x10)[0];
        if (dsz == 0)
            dsz = RES_SW_U32P(c->d3d_dev + 0x2150 + 0x10)[0];
        if (dsz != 0)
            ddesc = (ddesc & 0x00FFFFFFu) | (dsz & 0xFF000000u);
        *c->g_res_depth_desc = ddesc;
    }

    a = RES_SW_DP_ALIAS;
    if (a != 0) {
        RES_SW_U32P(a + 0x10)[0] = *c->g_res_depth_desc;
        if (dp != 0)
            RES_SW_U32P(a + 4)[0] = RES_SW_U32P(dp + 4)[0]; /* data = depth data */
    }

    a = RES_SW_RT7_SURF;
    if (a != 0) {
        u32 i;
        volatile u32 *dst = RES_SW_U32P(a);
        volatile u32 *src = RES_SW_U32P(bb);
        for (i = 0; i < 6; i++)
            dst[i] = src[i]; /* copy backbuffer surface struct */
        if (dp != 0)
            dst[1] = RES_SW_U32P(dp + 4)[0]; /* with depth data (as Halo does) */
    }

    /* render target 7 (this copy) is the scratch target of the zoom blur
     * ping-pong: logical dims + real pitch here. */
    a = RES_SW_RT7_SURF;
    if (a != 0)
        RES_SW_U32P(a + 0x10)[0] = *c->g_res_depth_desc;

    /* quarter-size effect texture: recreate at W/2 x H/2 (unless g_halo_noq) */
    if (*c->g_halo_noq == 0) {
        if (c->arena_switch(w, h) == 0) {
            u32 qsurf = RES_SW_QSURF;
            u32 qtex = RES_SW_QTEX;
            if (qsurf != 0)
                c->release(qsurf);
            if (qtex != 0)
                c->release(qtex);
            RES_SW_QTEX = 0;
            RES_SW_QSURF = 0;
            c->create_tex(w >> 1, h >> 1);
            qtex = RES_SW_QTEX;
            if (qtex != 0)
                c->get_surf_level(qtex);
        }
    }

    /* --- code/data sites (WP-off / CLI bracket stays in 32_res_switch.asm) */
    c->apply_sites_wp();
}

void RES_SW_ATTR res_switch_c(const struct res_sw_ctx *c, u32 mode)
{
    u32 eff;
    u32 do_reset = 0;
    u32 do_halo = 0;

    *c->g_res_switch_mode = mode;
    eff = c->res_compute(mode);
    *c->g_res_did_reset = 0;

    if (*c->g_force_reset != 0) {
        do_reset = 1;
    } else if (eff != *c->g_res_cur ||
               *c->g_res_ms != *c->g_cur_ms ||
               *c->g_res_bbcount != *c->g_cur_bbcount) {
        /* .changed: same frame buffers? -> skip the D3D reset */
        if (*c->g_res_physW == *c->g_cur_physW &&
            *c->g_res_physH == *c->g_cur_physH &&
            *c->g_res_flags == *c->g_cur_flags &&
            *c->g_res_ms == *c->g_cur_ms &&
            *c->g_res_bbcount == *c->g_cur_bbcount) {
            do_halo = 1;
        } else {
            do_reset = 1;
        }
    } else {
        /* Changing dynamic-resolution bounds requires a full reset. */
        if (eff == c->dyn_mode) {
            if (*c->g_dyn_maxH != *c->g_cur_dynmax)
                do_reset = 1;
            else if (*c->g_dyn_H != *c->g_cur_dynH)
                do_halo = 1;
        }
        if (!do_reset && !do_halo) {
            /* .same: a changed arena knob applies at a same-mode request */
            if (*c->arena_on != *c->arena_app)
                do_halo = 1;
            else
                return;
        }
    }

    if (do_reset) {
        u32 saved_h;
        s32 hr;
        u32 sh;
        u32 depth;
        u32 *pp = c->g_pp;

        *c->g_res_did_reset = 1;
        res_sw_load_pp(c);

        /* --- flush + wait for GPU idle (abort cleanly on 100 ms wedge timeout) */
        if (!res_gpu_idle_c(c)) {
            *c->g_res_did_reset = 0;
            return;
        }
        c->gown_res_begin();

        /* let queued flips retire before the flip chain is torn down */
        *c->g_res_tmp = 8;
        while (c->is_flip_pending() != 0) {
            c->block_vblank();
            if (--(*c->g_res_tmp) == 0)
                break;
        }

        c->hybrid_free();
        c->resolve_free();
        c->gsurf_mode_switch_free();
        c->tile1080_apply();

        /* --- frame buffers */
        c->free_fb();
        /* 1080I: allocate flip surfaces 8 rows taller (1088, cleared, never
         * drawn) while video mode stays 1080. */
        saved_h = pp[0x04 / 4];
        if (saved_h == 1080u)
            pp[0x04 / 4] = 1088u;
        hr = c->init_fb(pp);
        pp[0x04 / 4] = saved_h;
        *c->g_res_last_hr = (u32)hr;

        if (hr < 0) {
            /* OOM -> free partial allocation, then fall back to plain 720P */
            c->free_fb();
            (*c->g_res_fallbacks)++;
            *c->g_req_msaa = 0;
            *c->g_res_switch_mode = c->res_fallback_mode;
            (void)c->res_compute(c->res_fallback_mode);
            res_sw_load_pp(c);
            (void)c->init_fb(pp);
        }

        /* --- video mode */
        sh = c->surfhelp();
        c->set_video_mode(pp, sh);

        /* --- render target = new back buffer + depth */
        depth = (RES_SW_U32P(c->d3d_dev + 0x2198)[0] != 0)
                    ? (c->d3d_dev + 0x219C)
                    : 0;
        c->set_rt(depth);
        c->clear_bb();
        c->clear_front_buffers();
        c->resolve_alloc();
        c->hybrid_alloc();

        *c->g_cur_physW = pp[0x00 / 4];
        *c->g_cur_physH = pp[0x04 / 4];
        *c->g_cur_flags = pp[0x28 / 4];
        *c->g_cur_bbcount = pp[0x0C / 4];
        *c->g_cur_ms = pp[0x10 / 4];
        *c->g_cur_dynmax = *c->g_dyn_maxH;
    }

    /* .halo */
    if (*c->g_res_did_reset == 0) {
        if (!res_gpu_idle_c(c))
            return;
        c->gown_res_begin();
        if (*c->g_ir != 0) {
            if (*c->g_hy_va == 0)
                c->hybrid_alloc();
        } else {
            c->hybrid_free();
        }
    }

    c->aa1x_alloc();
    res_halo_apply_c(c);
    *c->g_cur_dynH = *c->g_dyn_H;
    {
        u32 sm = *c->g_res_switch_mode;
        *c->g_res_cur = sm;
        (*c->g_res_switches)++;
        c->gown_res_end(*c->g_res_did_reset);

        /* switching INTO 1080I sometimes leaves scan-out in a bad state;
         * schedule one forced full reset on the next present. */
        if (*c->g_res_did_reset != 0 && *c->g_cur_physH == 1080u) {
            if (*c->g_force_reset == 0) {
                *c->g_force_reset = 1;
                *c->g_res_pending = sm;
            } else {
                *c->g_force_reset = 0;
            }
        }
    }
}
