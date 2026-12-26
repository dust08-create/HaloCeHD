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

static u32 RES_SW_ATTR res_sw_diff(u32 *const *p, u32 n)
{
    while (n--) {
        if (*p[0] != *p[1])
            return 1;
        p += 2;
    }
    return 0;
}

struct res_pp_blk { u32 w[16]; };
struct res_sf_blk { u32 w[6]; };
static void RES_SW_ATTR res_sw_load_pp(const struct res_sw_ctx *c)
{
    u32 *pp = c->g_pp;
    *(struct res_pp_blk *)pp = *(const struct res_pp_blk *)c->g_boot_pp;
    pp[0x00 / 4] = *c->g_res_physW;
    pp[0x04 / 4] = *c->g_res_physH;
    pp[0x28 / 4] = *c->g_res_flags;
    pp[0x0C / 4] = *c->g_res_bbcount;
    pp[0x10 / 4] = *c->g_res_ms;
}

#define RES_GPU_IDLE_US 250000u /* 250 ms real wall time via calibrated pf_tsc_us */

static u8 res_idle_retries;

/* ---- #1171 Slice 1: Free-Running Triple Buffering + Safe Flip-Ring Reset ---- */
#define TB_PGRAPH_SURF   (*(volatile const u32 *)0xFD400710u)
#define TB_DEV_NUMBUFS   (*(volatile const u32 *)(0x18F800u + 0x214Cu))
#define TB_DEV_FPUT      (*(volatile const u32 *)(0x18F800u + 0x2B60u))
#define TB_DEV_FGET      (*(volatile const u32 *)(0x18F800u + 0x2518u))
#define TB_DEV_FLAGS     (*(volatile u32 *)(0x18F800u + 0x000Cu))
#define TB_MSTYPE        (*(volatile const u32 *)0x18F598u)
#define TB_BLOCK_IDLE    ((void (PP_STD *)(void))0x1885B0u)    /* D3D_KickOffAndWaitForIdle */
#define TB_BLOCK_VBL     ((void (PP_STD *)(void))0x181170u)    /* D3DDevice_BlockUntilVerticalBlank */

#define TB_AV_ENC_OPT    (*(void (PP_STD **)(u32, u32, u32, u32 *))0x1D67C0u) /* AvSendTVEncoderOption */

u32 tb_on = 1u;                 /* #1171/#1189: 1 = free-running triple buffer (non-AA, 3-buf, incl. 1080i); 0 = stock A/B */
u8  g_1080_field_inv = 0u;      /* #16/#1189: 0=stock 0x80C0 bit5 (Conexant), 1=invert bit5 (Focus/Xcalibur), 2=force 0 */
static u8 g_1080_enc_probed;    /* #16: 1 once AvSendTVEncoderOption(0x10) has initialized g_1080_field_inv */
static u32 tb_applied = 0xFFFFFFFFu;
u32 tb_reprogs;
u32 tb_pgraph_surf_last;
u32 tb_inflight_max;

/* #16/#1189/#1339: DIRQL-safe 1080i field-parity hooks at ALL THREE stock 0x80C0 reads
 * (0x00185B00 d3d_set_crtc_start, 0x0018A1FE q_d3d_miniport_isr, 0x0018A2AF d3d_service_pcrtc_vblank),
 * migrated from src/asm/32_res_switch.asm into owning res_switch.c. */
extern void crtc_field_hook(void);
extern void crtc_field_isr_hook(void);
extern void crtc_field_dpc_hook(void);
#if defined(__i386__)
__asm__(".text\n"
        "crtc_field_hook:\n"
        "    movw $0x80C0, %dx\n"
        "    inb  %dx, %al\n"
        "    cmpb $1, g_1080_field_inv\n"
        "    je   1f\n"
        "    ja   2f\n"
        "    jmp  0x00185B05\n"
        "1:  xorb $0x20, %al\n"
        "    jmp  0x00185B05\n"
        "2:  andb $0xDF, %al\n"
        "    jmp  0x00185B05\n"
        "crtc_field_isr_hook:\n"
        "    movw $0x80C0, %dx\n"
        "    inb  %dx, %al\n"
        "    cmpb $1, g_1080_field_inv\n"
        "    je   3f\n"
        "    ja   4f\n"
        "    jmp  0x0018A203\n"
        "3:  xorb $0x20, %al\n"
        "    jmp  0x0018A203\n"
        "4:  andb $0xDF, %al\n"
        "    jmp  0x0018A203\n"
        "crtc_field_dpc_hook:\n"
        "    movw $0x80C0, %dx\n"
        "    inb  %dx, %al\n"
        "    cmpb $1, g_1080_field_inv\n"
        "    je   5f\n"
        "    ja   6f\n"
        "    jmp  0x0018A2B4\n"
        "5:  xorb $0x20, %al\n"
        "    jmp  0x0018A2B4\n"
        "6:  andb $0xDF, %al\n"
        "    jmp  0x0018A2B4\n");

static void RES_SW_ATTR res_patch_jmp5(u32 site, const void *target)
{
    volatile u8 *p = (volatile u8 *)(uintptr_t)site;
    u32 rel = (u32)(uintptr_t)target - (site + 5u);
    p[0] = 0xE9u;
    *(volatile u32 *)(uintptr_t)(site + 1u) = rel;
}

static void RES_SW_ATTR res_install_field_hooks(void)
{
    u32 cr0, tmp;
    if (*(volatile const u8 *)0x00185B00u == 0xE9u) return;
    __asm__ volatile("pushfl\n\tcli\n\tmovl %%cr0, %0\n\tmovl %0, %1\n\tandl $0xFFFEFFFF, %1\n\tmovl %1, %%cr0"
                     : "=&r"(cr0), "=&r"(tmp) :: "memory");
    res_patch_jmp5(0x00185B00u, (const void *)crtc_field_hook);
    res_patch_jmp5(0x0018A1FEu, (const void *)crtc_field_isr_hook);
    res_patch_jmp5(0x0018A2AFu, (const void *)crtc_field_dpc_hook);
    __asm__ volatile("movl %0, %%cr0\n\tpopfl" :: "r"(cr0) : "memory");
}
#endif

/* TB_RING_BEGIN (tools/hosttest/tb_flip_test.go compiles this block as is) */
static u8 RES_SW_ATTR res_field_inv_for_enc(u32 enc)
{
    /* #16: 2001 XDK 0x185B00 expects Conexant (0) polarity; Focus (1) & Xcalibur (2) invert 0x80C0 bit 5 (5838/OXOS video.cpp) */
    return (u8)(enc != 0u);
}

static void RES_SW_ATTR tb_ring_params(u32 on, u32 num_bufs, u32 is_aa, u32 phys_h, u32 *out_w, u32 *out_m)
{
    if (is_aa || num_bufs < 3u) {
        *out_m = 2u;
        *out_w = 1u;
        return;
    }
    *out_m = 3u;
    (void)phys_h;
    *out_w = on ? 1u : 2u;
}

static u32 RES_SW_ATTR tb_should_skip_lim(u32 on, u32 fps60, u32 num_bufs, u32 is_aa, u32 phys_h, u32 inflight, u32 loading)
{
    (void)phys_h;
    return (on && fps60 && num_bufs >= 3u && !is_aa && inflight < 2u && !loading) ? 1u : 0u;
}
/* TB_RING_END */

void RES_SW_ATTR tb_drain_before_reset(void)
{
    u32 tries = 8u;
    TB_BLOCK_IDLE();
    while ((s32)(TB_DEV_FPUT - TB_DEV_FGET) > 0 && tries--)
        TB_BLOCK_VBL();
    TB_BLOCK_VBL();
    TB_DEV_FLAGS &= ~0x100u;
}

void RES_SW_ATTR tb_program_flip_ring(u32 phys_h)
{
    u32 w = 1u, m = 2u, *p;
    tb_ring_params(tb_on, TB_DEV_NUMBUFS, (TB_MSTYPE & 0x3000u) != 0u, phys_h, &w, &m);
    if (!gown_rawok()) return;
    gown_begin(GOR_HYB);
    if ((p = push_begin(4)) != 0) {
        PUSH_HDR(0x0120u, 3u); /* NV097_SET_FLIP_READ, SET_FLIP_WRITE, SET_FLIP_MODULO */
        PUSH_EMIT(0u);
        PUSH_EMIT(w);
        PUSH_EMIT(m);
        (void)push_end();
    }
    push_kick();
    gown_end(GOR_HYB, 0u);
    TB_BLOCK_IDLE();
    tb_applied = tb_on;
    tb_reprogs++;
    tb_pgraph_surf_last = TB_PGRAPH_SURF;
}

void RES_SW_ATTR pp_tb_tick_c(u32 phys_h)
{
    u32 inf = TB_DEV_FPUT - TB_DEV_FGET;
    tb_pgraph_surf_last = TB_PGRAPH_SURF;
    if (inf < 8u && inf > tb_inflight_max) tb_inflight_max = inf;
    if (tb_applied != tb_on && g_res_pending == 0xFFFFFFFFu && !g_loading_seen) {
        tb_drain_before_reset();
        tb_program_flip_ring(phys_h);
    }
}

u32 RES_SW_ATTR tb_skip_lim_c(u32 phys_h)
{
    return tb_should_skip_lim(tb_on, set_fps, TB_DEV_NUMBUFS, (TB_MSTYPE & 0x3000u) != 0u,
                              phys_h, TB_DEV_FPUT - TB_DEV_FGET, g_loading_seen);
}

/* Flush + wait until PFIFO drained (Put == Get) and PGRAPH is idle (0xFD400700 == 0), bounded to 250 ms.
 * Returns 1 when idle, 0 on timeout (caller restores current mode state and retries). */
int RES_SW_ATTR res_gpu_idle_c(const struct res_sw_ctx *c)
{
    volatile u32 *dev = RES_SW_U32P(c->d3d_dev);
    u32 t0, cap = pf_tsc_us * RES_GPU_IDLE_US;
    c->kickoff();
    t0 = pf_now();
    for (;;) {
        u32 put = dev[0];
        u32 regs = dev[0x2304 / 4];
        u32 get = RES_SW_U32P(regs)[0x44 / 4];
        if (((put ^ get) & 0x0FFFFFFFu) == 0 && RES_SW_U32P(0xFD400700u)[0] == 0u)
            return 1;
        if ((u32)(pf_now() - t0) >= cap)
            return 0;
        c->waitstep();
    }
}

/* Halo window/title-safe globals, screen/depth/RT7 descriptors, quarter-size
 * texture (unless g_halo_noq) and the resolution site table. */
void RES_SW_ATTR res_halo_apply_c(const struct res_sw_ctx *c)
{
    volatile u16 *win = (volatile u16 *)0x1F8C5C;
    volatile u32 *rh = (volatile u32 *)0x2E359C; /* 0:a0 1:a1 2:bb 3:dp 4:qtex 6:qsurf 21:dpa 22:rt7 */
    u32 w = *c->g_res_W, h = *c->g_res_H, dev = c->d3d_dev;
    u32 bb_sz = RES_SW_U32P(dev + 0x2160)[0];
    u32 sz, desc, dd, bb, dp, a;

    /* --- Halo fixups: window + title safe (3/40 .. 37/40 of each axis) */
    *(volatile u32 *)win = 0;
    win[2] = (u16)h;
    win[3] = (u16)w;
    win[4] = (u16)((h * 3u) / 40u);
    win[5] = (u16)((w * 3u) / 40u);
    win[6] = (u16)((h * 37u) / 40u);
    win[7] = (u16)((w * 37u) / 40u);

    /* alias pitch from the REAL surface (1080: D3D picks pitch 10240, not
     * 1920*4 -> zoom/screen effects sheared at 1080i). With an MSAA resolve
     * target the aliases point at that 1x surface instead. */
    sz = *c->g_resolve_va ? RES_SW_U32P(c->g_resolve_surf + 0x10)[0] : bb_sz;
    if (sz != 0)
        *c->g_res_pitchW = ((sz >> 24) + 1u) << 4; /* pitch/64 -> pixels (32bpp) */

    /* framebuffer alias descriptors */
    desc = c->res_site_desc();
    bb = rh[2];
    dp = rh[3];

    if ((a = rh[0]) != 0)
        RES_SW_U32P(a)[4] = desc;

    dd = *c->g_res_depth_desc;
    if ((a = rh[1]) != 0) {
        u32 dsz = RES_SW_U32P(dev + 0x21AC)[0];
        RES_SW_U32P(a)[4] = desc;
        RES_SW_U32P(a)[1] = RES_SW_U32P(bb)[1]; /* data = backbuffer data */

        /* depth-memory descriptors (depth alias, RT7): logical dims with the
         * DEPTH buffer's pitch (2x/4x wide under MSAA; the screen alias may
         * point at the 1x resolve surface instead) */
        if (dsz == 0)
            dsz = bb_sz;
        dd = desc;
        if (dsz != 0)
            dd = (dd & 0x00FFFFFFu) | (dsz & 0xFF000000u);
        *c->g_res_depth_desc = dd;
    }

    if ((a = rh[21]) != 0) {
        RES_SW_U32P(a)[4] = dd;
        if (dp != 0)
            RES_SW_U32P(a)[1] = RES_SW_U32P(dp)[1]; /* data = depth data */
    }

    /* render target 7 (scratch target of zoom blur ping-pong): copy backbuffer
     * surface struct, point data at depth buffer, set logical dims + real pitch. */
    if ((a = rh[22]) != 0) {
        *(struct res_sf_blk *)a = *(const struct res_sf_blk *)bb;
        if (dp != 0)
            RES_SW_U32P(a)[1] = RES_SW_U32P(dp)[1];
        RES_SW_U32P(a)[4] = dd;
    }

    /* quarter-size effect texture: recreate at W/2 x H/2 (unless g_halo_noq) */
    if (*c->g_halo_noq == 0 && c->arena_switch(w, h) == 0) {
        if ((a = rh[6]) != 0) c->release(a);
        if ((a = rh[4]) != 0) c->release(a);
        rh[4] = 0;
        rh[6] = 0;
        c->create_tex(w >> 1, h >> 1);
        if ((a = rh[4]) != 0) c->get_surf_level(a);
    }

    /* --- code/data sites (WP-off / CLI bracket stays in 32_res_switch.asm) */
    c->apply_sites_wp();
}

void RES_SW_ATTR res_switch_c(const struct res_sw_ctx *c, u32 mode)
{
    u32 eff;
    u32 do_reset = 0;
    u32 sm;

    *c->g_res_switch_mode = mode;
    eff = c->res_compute(mode);
    *c->g_res_did_reset = 0;

    if (*c->g_force_reset != 0 || res_sw_diff(&c->g_res_ms, 2u)) {
        do_reset = 1;
    } else if (eff != *c->g_res_cur) {
        /* .changed: same frame buffers? -> skip the D3D reset */
        do_reset = res_sw_diff(&c->g_res_physW, 3u);
    } else if (eff == c->dyn_mode && *c->g_dyn_maxH != *c->g_cur_dynmax) {
        /* Changing dynamic-resolution bounds requires a full reset. */
        do_reset = 1;
    } else if (!(eff == c->dyn_mode && *c->g_dyn_H != *c->g_cur_dynH) &&
               *c->arena_on == *c->arena_app) {
        return;
    }

    /* --- flush + wait for GPU idle (on timeout, restore current mode and retry next Present) */
    if (!res_gpu_idle_c(c)) {
        (void)c->res_compute(*c->g_res_cur);
        if (++res_idle_retries <= 4u)
            *c->g_res_pending = mode;
        else
            res_idle_retries = 0;
        return;
    }
    res_idle_retries = 0;
    c->gown_res_begin();

    if (do_reset) {
        u32 saved_h;
        s32 hr;
        u32 depth;
        u32 *pp = c->g_pp;

        *c->g_res_did_reset = 1;
        res_sw_load_pp(c);

        /* let queued flips retire before the flip chain is torn down (#1171: drain both
         * D3D is_flip_pending and FPUT-FGET, wait one extra vblank edge so any active vblank
         * ISR NV_PGRAPH_INCREMENT finishes, and clear stale deferred FLIP_STALL bit). */
        *c->g_res_tmp = 8;
        while (c->is_flip_pending() != 0 ||
               (s32)(RES_SW_U32P(c->d3d_dev + 0x2B60u)[0] - RES_SW_U32P(c->d3d_dev + 0x2518u)[0]) > 0) {
            c->block_vblank();
            if (--(*c->g_res_tmp) == 0)
                break;
        }
        c->block_vblank();
        RES_SW_U32P(c->d3d_dev + 0x000Cu)[0] &= ~0x100u;

        c->hybrid_free();
        c->resolve_free();
        c->gsurf_mode_switch_free();
        c->tile1080_apply();

        /* #1335: release quarter-size effect texture BEFORE fb_pool_resize so its D3D contiguous
         * surface never pins upper 64 MB during a 720P -> 1080I pool grow (recreated in res_halo_apply_c). */
        if (*c->g_halo_noq == 0 && *c->arena_on == 0) {
            volatile u32 *rh = RES_SW_U32P(0x2E359Cu);
            u32 qa;
            if ((qa = rh[6]) != 0) c->release(qa);
            if ((qa = rh[4]) != 0) c->release(qa);
            rh[4] = 0;
            rh[6] = 0;
        }

        /* --- frame buffers */
        c->free_fb();
        fb_pool_resize(pp[0x04 / 4], pp[0x10 / 4]);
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
            fb_pool_resize(720u, 0u);
            (*c->g_res_fallbacks)++;
            *c->g_req_msaa = 0;
            *c->g_res_switch_mode = c->res_fallback_mode;
            (void)c->res_compute(c->res_fallback_mode);
            res_sw_load_pp(c);
            (void)c->init_fb(pp);
        }

        /* --- video mode */
        if (!g_1080_enc_probed) {
            u32 enc = 0u;
            g_1080_enc_probed = 1u;
            TB_AV_ENC_OPT(RES_SW_U32P(c->d3d_dev + 0x2308u)[0], 0x10u, 0u, &enc);
            g_1080_field_inv = res_field_inv_for_enc(enc);
        }
#if defined(__i386__)
        res_install_field_hooks();
#endif
        c->set_video_mode(pp, c->surfhelp());
        /* #1339: shift NV2A PRAMDAC FP_VSYNC_START/END +4 frame lines (+2 field lines, preserving
         * interlace parity) on Focus/Xcalibur 1080i so line 1079 doesn't wrap to top scanline 0. */
        if (pp[0x04 / 4] >= 1080u) {
            volatile u32 *fp_vs = (volatile u32 *)0xFD68080Cu;
            volatile u32 *fp_ve = (volatile u32 *)0xFD680810u;
            u32 vs = *fp_vs, ve = *fp_ve;
            u32 adj = (u32)(g_1080_field_inv == 1u) & (u32)(vs == 1083u) & (u32)(ve == 1093u);
            *fp_vs = vs + (adj << 2);
            *fp_ve = ve + (adj << 2);
        }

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
    } else {
        /* .halo */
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
    sm = *c->g_res_switch_mode;
    *c->g_res_cur = sm;
    (*c->g_res_switches)++;
    c->gown_res_end(do_reset);
    if (do_reset)
        tb_program_flip_ring(*c->g_cur_physH);

    /* switching INTO 1080I sometimes leaves scan-out in a bad state;
     * schedule one forced full reset on the next present. */
    if (do_reset && *c->g_cur_physH == 1080u) {
        u32 fr = (*c->g_force_reset == 0);
        *c->g_force_reset = fr;
        if (fr)
            *c->g_res_pending = sm;
    }
}
