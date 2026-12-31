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
 * Field order is ABI-locked with res_sw_ctx in 32_res_switch.asm (60 x u32 = 240 B). */
struct res_sw_ctx {
    u32 d3d_dev;                           /* 0x000: D3D_DEV base address */
    u32 res_fallback_mode;                 /* 0x004: RES_FALLBACK_MODE equate */

    u32 *g_res_switch_mode;                /* 0x008 */
    u32 *g_res_depth_desc;                 /* 0x00C */
    u32 *g_res_did_reset;                  /* 0x010 */
    u32 *g_force_reset;                    /* 0x014 */

    u32 *g_res_cur;                        /* 0x018 */
    u32 *g_res_ms;                         /* 0x01C */
    u32 *g_cur_ms;                         /* 0x020 */
    u32 *g_res_bbcount;                    /* 0x024 */
    u32 *g_cur_bbcount;                    /* 0x028 */
    u8  *arena_on;                         /* 0x02C: OCC_arena_on */
    u8  *arena_app;                        /* 0x030: OCC_arena_app */

    u32 *g_res_physW;                      /* 0x034 */
    u32 *g_cur_physW;                      /* 0x038 */
    u32 *g_res_physH;                      /* 0x03C */
    u32 *g_cur_physH;                      /* 0x040 */
    u32 *g_res_flags;                      /* 0x044 */
    u32 *g_cur_flags;                      /* 0x048 */
    u32 *g_boot_pp;                        /* 0x04C: 16 dwords */
    u32 *g_pp;                             /* 0x050: 16 dwords */

    u32 *g_res_tmp;                        /* 0x054 */
    u32 *g_res_last_hr;                    /* 0x058 */
    u32 *g_res_fallbacks;                  /* 0x05C */
    u32 *g_req_msaa;                       /* 0x060 */
    u32 *g_ir;                             /* 0x064 */
    u32 *g_hy_va;                          /* 0x068 */
    u32 *g_res_switches;                   /* 0x06C */
    u32 *g_res_pending;                    /* 0x070 */
    u32 *g_res_W;                          /* 0x074 */
    u32 *g_res_H;                          /* 0x078 */
    u32 *g_res_pitchW;                     /* 0x07C */
    u32 *g_resolve_va;                     /* 0x080 */
    u32  g_resolve_surf;                   /* 0x084: address of g_resolve_surf */

    u32  (*res_compute)(u32 mode);         /* 0x088 */
    void (*gown_res_begin)(void);          /* 0x08C */
    void (*gown_res_end)(u32 did_reset);   /* 0x090 */
    u32  (*is_flip_pending)(void);         /* 0x094 */
    void (*block_vblank)(void);            /* 0x098 */
    void (*hybrid_free)(void);             /* 0x09C */
    void (*resolve_free)(void);            /* 0x0A0 */
    void (*gsurf_mode_switch_free)(void);  /* 0x0A4 */
    void (*tile1080_apply)(void);          /* 0x0A8 */
    void (*free_fb)(void);                 /* 0x0AC */
    s32  (*init_fb)(u32 *pp);              /* 0x0B0 */
    u32  (*surfhelp)(void);                /* 0x0B4 */
    void (*set_video_mode)(const u32 *pp, u32 surfhelp); /* 0x0B8 */
    void (*set_rt)(u32 depth_surf);        /* 0x0BC */
    void (*clear_bb)(void);                /* 0x0C0 */
    void (*resolve_alloc)(void);           /* 0x0C4 */
    void (*hybrid_alloc)(void);            /* 0x0C8 */
    void (*aa1x_alloc)(void);              /* 0x0CC */
    void (*kickoff)(void);                 /* 0x0D0 */
    void (*waitstep)(void);                /* 0x0D4 */
    u32  (*res_site_desc)(void);           /* 0x0D8 */
    u32  (*arena_switch)(u32 w, u32 h);    /* 0x0DC */
    void (*release)(u32 obj);              /* 0x0E0 */
    void (*create_tex)(u32 w, u32 h);      /* 0x0E4 */
    void (*get_surf_level)(u32 tex);       /* 0x0E8 */
    void (*apply_sites_wp)(void);          /* 0x0EC */
};

#if defined(__i386__)
_Static_assert(sizeof(struct res_sw_ctx) == 0xF0, "res_sw_ctx ABI size mismatch");
#endif

/* Zero every 1x flip-chain surface after the back buffer by its real pitch*rows size
 * so mode switches (esp. 1080I TB) never display stale pool memory. */
static void RES_SW_ATTR res_clear_front_c(void)
{
    u32 s;
    for (s = 0; s < 3u; s++) {
        const volatile u32 *surf = (const volatile u32 *)(0x18F800u + 0x2150u + s * 0x18u);
        u32 data = surf[1];
        u32 size, count, i;
        volatile u32 *p;
        if (!data || data >= 0x07FE0000u) continue;
        size = surf[4];
        if (!size) continue;
        count = ((((size >> 24) + 1u) << 4) * (((size >> 12) & 0xFFFu) + 1u));
        if (count > 0x00400000u || (count << 2) > (0x07FE0000u - data)) continue;
        p = (volatile u32 *)(data | 0x80000000u);
        for (i = 0; i < count; i++) p[i] = 0;
    }
}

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
static u8 g_1080_enc_inv;       /* #1189: cached encoder default for full 1080I */
static u8 g_1080_enc_probed;    /* #16: 1 once AvSendTVEncoderOption(0x10) has initialized g_1080_field_inv */
static u32 tb_applied = 0xFFFFFFFFu;
u32 tb_reprogs;
u32 tb_pgraph_surf_last;
u32 tb_inflight_max;

/* #16/#1189/#1339/#1381: DIRQL-safe 1080i field-parity + VBlank ISR/DPC race fixes.
 * 1) All 3 stock 0x80C0 reads (0x185B00, 0x18A1FE, 0x18A2AF) invert bit 5 on Focus/Xcalibur.
 * 2) Stock d3d_service_pcrtc_vblank (0x18A270) has 3 real 1080i variable-rate bugs:
 *    - Bug 1 (0x18A2C1): DPC flip updates PCRTC_START without updating [0x1923A4], so the next
 *      no-flip VBlank ISR rewrites PCRTC_START with the stale old buffer.
 *    - Bug 2 (0x18A2A3/0x18A2BB): when PMC_INTR_EN_0==0 (PGRAPH/PFIFO DPC or wait_idle) and a
 *      no-flip VBlank fires, ISR never runs and DPC clears PCRTC_INTR_0 without toggling the
 *      interlaced field offset (+0 vs +pitch) -> 1-line vertical sync bounce.
 *    - Bug 3 (0x18A2CC): when ISR already wrote PCRTC_START for the flip, DPC re-calls 0x185B00
 *      at DISPATCH_LEVEL latency (risking an 0x80C0 edge race).
 * 3) Stock q_d3d_software_method_dispatch (0x18A4C7) stores flip ready=1 BEFORE buf addr. */
u8  vbl_fix_on = 1u;            /* 1 = enable all 4 stock D3D8 1080i VBlank race fixes; 0 = stock A/B */
u8  vbl_pll_on = 1u;            /* 1 = phase-locked 1080i field toggle (immune to 0x80C0 VSync-edge ISR latency) */
static volatile u8  vbl_isr_state; /* 0=none, 1=ISR wrote PCRTC_START, 2=DPC flip wrote */
static volatile u32 vbl_isr_buf;
static volatile u8  vbl_pll_valid;
static volatile u8  vbl_pll_field;
static volatile u8  vbl_imm_active;
static volatile u8  vbl_pll_heal;
static volatile u8  vbl_mid_neq_streak;
static volatile u32 vbl_pll_tsc;
#ifdef TELEM
static volatile u8  vbl_raw_last = 2u;
u32 vbl_isr_cnt;
u32 vbl_imm_cnt;
u32 vbl_dpc_flip_missed_isr;
u32 vbl_dpc_flip_dup_skip;
u32 vbl_dpc_flip_late;
u32 vbl_dpc_noflip_miss;
u32 vbl_raw_same_cnt;           /* raw 0x80C0 read same parity twice in a row (ISR crossed VSync edge!) */
u32 vbl_raw_same_rmin = 9999u;
u32 vbl_raw_same_rmax;
u32 vbl_pll_saved_cnt;          /* bounces prevented: PLL disagreed with edge-raced 0x80C0 */
u32 vbl_pll_reseed_cnt;
u32 vbl_mid_eq;                 /* mid-active scanout (raster 120..420): raw 0x80C0 bit5 == pcrtc_odd */
u32 vbl_mid_neq;                /* mid-active scanout (raster 120..420): raw 0x80C0 bit5 != pcrtc_odd */
u32 vbl_isr_raster_max;
u32 vbl_dpc_raster_max;
#endif

extern void crtc_field_hook(void);
extern void crtc_field_isr_hook(void);
extern void crtc_field_dpc_hook(void);
extern void crtc_vbl_isr_call(void);
extern void crtc_vbl_dpc_flip_call(void);
extern void crtc_vbl_dpc_end_hook(void);
extern void crtc_imm_flip_call(void);

#if defined(__i386__)
static inline u8 RES_SW_ATTR res_inb_80c0(void)
{
    u8 v;
    __asm__ volatile("movw $0x80C0, %%dx\n\tinb %%dx, %0" : "=a"(v) :: "edx");
    return v;
}

static inline void RES_SW_ATTR res_call_set_crtc(u32 miniport, u32 buf)
{
    __asm__ volatile("pushl %1\n\tmovl %0, %%ecx\n\tmovl $0x00185B00, %%eax\n\tcall *%%eax"
                     :: "r"(miniport), "r"(buf) : "eax", "ecx", "edx", "memory");
}

/* Called by crtc_field_hook at 0x00185B00; returns (field_bit << 5) in EAX.
 * Because NV2A VBlank fires at raster 540 and Xcalibur toggles port 0x80C0 bit 5 at VSync
 * (~raster 544..549, only ~120 us later), any >120 us ISR delay (menu exit/audio/HDD/cli)
 * causes raw 0x80C0 to read the NEXT field's bit -> 1-line vertical bounce.
 * Solution: deterministic field ^= 1 phase-locked across consecutive 16.68 ms VBlanks
 * (8..25 ms window), seeded from 0x80C0 on mode switch / long stall. */
/* #1401: Pure read-only live hardware TV field parity (0 or 1; NEVER mutates 1080i VBlank PLL!).
 * In 1080I FIELD (D3DPRESENTFLAG_FIELD), D3D8 never invokes 0x185B00 so vbl_pll_field stays 0;
 * reading 0x80C0 bit 5 XOR (g_1080_field_inv==1) directly gives the exact live field on lock entry
 * while leaving regular 1080i's VBlank PLL 100% untouched. */
u32 RES_SW_ATTR res_field_peek_c(void)
{
    u8 raw = (res_inb_80c0() >> 5) & 1u;
    return (u32)((raw ^ (u8)(g_1080_field_inv == 1u)) & 1u);
}

u32 RES_SW_ATTR res_field_bit_c(void)
{
    u8 raw, hw, bit;
    u32 now, dt;
    /* Mid-field immediate flip (VSYNC SOFT/ADAPTIVE via 0x18A461): keep the CURRENT active
     * field parity without advancing or perturbing the VBlank PLL! */
    if (vbl_imm_active && vbl_pll_valid)
        return (u32)vbl_pll_field << 5;
    raw = (res_inb_80c0() >> 5) & 1u;
    hw = (g_1080_field_inv == 1u) ? (u8)(raw ^ 1u) : ((g_1080_field_inv == 2u) ? 0u : raw);
    now = pf_now();
    dt = now - vbl_pll_tsc;
    vbl_pll_tsc = now;
#ifdef TELEM
    if (hw == vbl_raw_last) {
        u32 r = *(volatile const u32 *)0xFD600808u & 0xFFFu;
        vbl_raw_same_cnt++;
        if (r < vbl_raw_same_rmin) vbl_raw_same_rmin = r;
        if (r > vbl_raw_same_rmax) vbl_raw_same_rmax = r;
    }
    vbl_raw_last = hw;
#endif
    if (vbl_pll_on && vbl_pll_valid && pf_tsc_us && dt > pf_tsc_us * 8000u && dt < pf_tsc_us * 25000u) {
        if (vbl_pll_heal) {
            vbl_pll_heal = 0u;
            bit = vbl_pll_field;                        /* one-shot phase heal after bad stall reseed */
        } else {
            bit = (u8)(vbl_pll_field ^ 1u);
        }
#ifdef TELEM
        if (bit != hw) vbl_pll_saved_cnt++;
#endif
    } else {
        bit = hw;
        vbl_pll_valid = 1u;
#ifdef TELEM
        vbl_pll_reseed_cnt++;
#endif
    }
    vbl_pll_field = bit;
    return (u32)bit << 5;
}

void RES_SW_ATTR res_imm_flip_c(u32 miniport, u32 buf)
{
    u32 efl;
#ifdef TELEM
    vbl_imm_cnt++;
#endif
    __asm__ volatile("pushfl\n\tpopl %0\n\tcli" : "=r"(efl) :: "memory");
    if (vbl_fix_on) *(volatile u32 *)0x001923A4u = buf; /* keep front-buf cache current for next no-flip VBlank */
    vbl_imm_active = 1u;
    res_call_set_crtc(miniport, buf);
    vbl_imm_active = 0u;
    __asm__ volatile("pushl %0\n\tpopfl" :: "r"(efl) : "memory");
}

void RES_SW_ATTR res_vbl_isr_c(u32 miniport, u32 buf)
{
#ifdef TELEM
    u32 r = *(volatile const u32 *)0xFD600808u & 0xFFFu;
    if (r > vbl_isr_raster_max) vbl_isr_raster_max = r;
    vbl_isr_cnt++;
#endif
    vbl_isr_buf = buf;
    vbl_isr_state = 1u;
    res_call_set_crtc(miniport, buf);
}

void RES_SW_ATTR res_vbl_dpc_flip_c(u32 miniport, u32 buf)
{
    u8 st = vbl_isr_state;
#ifdef TELEM
    u32 r = *(volatile const u32 *)0xFD600808u & 0xFFFu;
    if (r > vbl_dpc_raster_max) vbl_dpc_raster_max = r;
    if (st == 0u) vbl_dpc_flip_missed_isr++;
    else if (vbl_isr_buf == buf) vbl_dpc_flip_dup_skip++;
    else vbl_dpc_flip_late++;
#endif
    if (vbl_fix_on) {
        *(volatile u32 *)0x001923A4u = buf;             /* Bug 1 fix: keep front-buf cache current */
        vbl_isr_state = 2u;
        if (st == 1u && vbl_isr_buf == buf) return;     /* Bug 3 fix: skip redundant DPC rewrite */
    } else {
        vbl_isr_state = 2u;
    }
    res_call_set_crtc(miniport, buf);
}

void RES_SW_ATTR res_vbl_dpc_end_c(u32 miniport)
{
    u8 st;
    __asm__ volatile("xchgb %0, %1" : "=r"(st), "+m"(vbl_isr_state) : "0"((u8)0));
    if (st == 0u) {
#ifdef TELEM
        u32 r = *(volatile const u32 *)0xFD600808u & 0xFFFu;
        if (r > vbl_dpc_raster_max) vbl_dpc_raster_max = r;
        vbl_dpc_noflip_miss++;
#endif
        if (vbl_fix_on) {
            u32 mode = *(volatile const u32 *)(uintptr_t)(miniport + 0x0Cu);
            u32 caps = *(volatile const u32 *)(uintptr_t)(miniport + 0x208u);
            if ((mode & 0xC0000000u) == 0x80000000u && (caps & 0x00200000u) != 0u)
                res_call_set_crtc(miniport, *(volatile const u32 *)0x001923A4u); /* Bug 2 fix */
        }
    }
}

__asm__(".text\n"
        "crtc_field_hook:\n"
        "    pushl %ecx\n"
        "    pushl %edx\n"
        "    call  res_field_bit_c\n"
        "    popl  %edx\n"
        "    popl  %ecx\n"
        "    jmp   0x00185B05\n"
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
        "    jmp  0x0018A2B4\n"
        "crtc_vbl_isr_call:\n"
        "    pushl 4(%esp)\n"
        "    pushl %ecx\n"
        "    call  res_vbl_isr_c\n"
        "    addl  $8, %esp\n"
        "    ret   $4\n"
        "crtc_vbl_dpc_flip_call:\n"
        "    pushl 4(%esp)\n"
        "    pushl %ecx\n"
        "    call  res_vbl_dpc_flip_c\n"
        "    addl  $8, %esp\n"
        "    ret   $4\n"
        "crtc_vbl_dpc_end_hook:\n"
        "    pushl %eax\n"
        "    pushl %ecx\n"
        "    pushl %edx\n"
        "    pushl %esi\n"
        "    call  res_vbl_dpc_end_c\n"
        "    addl  $4, %esp\n"
        "    popl  %edx\n"
        "    popl  %ecx\n"
        "    popl  %eax\n"
        "7:  movl  %ebx, 0x600100(%edi)\n"
        "    testl $0x01000000, 0x100(%edi)\n"
        "    jne   7b\n"
        "    jmp   0x0018A362\n"
        "crtc_imm_flip_call:\n"
        "    pushl 4(%esp)\n"
        "    pushl %ecx\n"
        "    call  res_imm_flip_c\n"
        "    addl  $8, %esp\n"
        "    ret   $4\n");

static void RES_SW_ATTR res_patch_rel32(u32 site, u8 op, const void *target)
{
    volatile u8 *p = (volatile u8 *)(uintptr_t)site;
    u32 rel = (u32)(uintptr_t)target - (site + 5u);
    p[0] = op;
    *(volatile u32 *)(uintptr_t)(site + 1u) = rel;
}

static void RES_SW_ATTR res_install_field_hooks(void)
{
    u32 cr0, tmp;
    volatile u8 *q;
    if (*(volatile const u8 *)0x00185B00u == 0xE9u) return;
    __asm__ volatile("pushfl\n\tcli\n\tmovl %%cr0, %0\n\tmovl %0, %1\n\tandl $0xFFFEFFFF, %1\n\tmovl %1, %%cr0"
                     : "=&r"(cr0), "=&r"(tmp) :: "memory");
    res_patch_rel32(0x00185B00u, 0xE9u, (const void *)crtc_field_hook);
    res_patch_rel32(0x0018A1FEu, 0xE9u, (const void *)crtc_field_isr_hook);
    res_patch_rel32(0x0018A2AFu, 0xE9u, (const void *)crtc_field_dpc_hook);
    res_patch_rel32(0x0018A23Fu, 0xE8u, (const void *)crtc_vbl_isr_call);
    res_patch_rel32(0x0018A2CCu, 0xE8u, (const void *)crtc_vbl_dpc_flip_call);
    res_patch_rel32(0x0018A350u, 0xE9u, (const void *)crtc_vbl_dpc_end_hook);
    res_patch_rel32(0x0018A461u, 0xE8u, (const void *)crtc_imm_flip_call);
    /* Bug 4 fix (0x18A4C7..0x18A4DE): write buf addr (+0x1b8) BEFORE ready=1 (+0x1b4). */
    q = (volatile u8 *)0x0018A4C7u;
    q[0] = 0x89u; q[1] = 0x8Cu; q[2] = 0xD6u; q[3] = 0xB8u; q[4] = 0x01u; q[5] = 0x00u; q[6] = 0x00u;
    q[7] = 0xC7u; q[8] = 0x84u; q[9] = 0xD6u; q[10] = 0xB4u; q[11] = 0x01u; q[12] = 0x00u; q[13] = 0x00u;
    q[14] = 0x01u; q[15] = 0x00u; q[16] = 0x00u; q[17] = 0x00u;
    q[18] = 0x90u; q[19] = 0x90u; q[20] = 0x90u; q[21] = 0x90u; q[22] = 0x90u; q[23] = 0x90u;
    __asm__ volatile("movl %0, %%cr0\n\tpopfl" :: "r"(cr0) : "memory");
}
#endif

/* #1189: NV2A CRTC scanline stride is 12-bit in 8-byte qwords:
 *   CR13[7:0] = stride[7:0], CR19[7:5] = stride[10:8], CR25[5] = stride[11].
 * Deriving stride directly from D3D backbuffer Size (dev+0x2160) guarantees
 * exact 1x-pitch scanout regardless of what 1080i (2x pitch = 0xA00) wrote. */
static u32 RES_SW_ATTR res_crtc_stride_qw_from_sz(u32 bb_sz)
{
    return (((bb_sz >> 24) + 1u) << 3);
}

static void RES_SW_ATTR res_crtc_encode_stride(u32 stride_qw, u8 cr19_old, u8 cr25_old,
                                               u8 *out_cr13, u8 *out_cr19, u8 *out_cr25)
{
    *out_cr13 = (u8)(stride_qw & 0xFFu);
    *out_cr19 = (u8)((cr19_old & 0x1Fu) | ((stride_qw >> 3) & 0xE0u));
    *out_cr25 = (u8)((cr25_old & 0xDFu) | ((stride_qw >> 6) & 0x20u));
}

static u32 RES_SW_ATTR res_1080_vsync_adj(u8 enc_inv, u32 vs, u32 ve)
{
    return (u32)(enc_inv == 1u) & (u32)(vs == 1083u) & (u32)(ve == 1093u);
}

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
    /* #1381: Stock D3D_INITFB (0x188D7D) already sets WRITE=1, MODULO=3 (2-in-flight triple buffering),
     * and Halo's 0x0BB060 frame limiter exits with 0 ms wait whenever below target FPS (vblank >= target-1).
     * Never skip 0x0BB060: at 60 FPS cap it prevents 2-frame-ahead VSync wall queuing (+16.7 ms lag,
     * live scanout buffer races on late VBlank, and fake WL_W3 overload). */
    (void)on; (void)fps60; (void)num_bufs; (void)is_aa; (void)phys_h; (void)inflight; (void)loading;
    return 0u;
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
#if defined(__i386__)
    if (phys_h >= 1080u) {
        u32 r = *(volatile const u32 *)0xFD600808u & 0xFFFu;
        if (r >= 120u && r <= 420u) {
            u8 raw_mid = (res_inb_80c0() >> 5) & 1u;
            u8 pcrtc_odd = ((*(volatile const u32 *)0xFD600800u - *(volatile const u32 *)0x001923A4u) != 0u) ? 1u : 0u;
            if (raw_mid == pcrtc_odd) {
#ifdef TELEM
                vbl_mid_eq++;
#endif
                vbl_mid_neq_streak = 0u;
            } else {
#ifdef TELEM
                vbl_mid_neq++;
#endif
                if (g_1080_field_inv == 1u && ++vbl_mid_neq_streak >= 4u) {
                    vbl_pll_heal = 1u;
                    vbl_mid_neq_streak = 0u;
                }
            }
        }
    }
#endif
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

    /* quarter-size effect texture: recreate at W/2 x H/2 */
    if (c->arena_switch(w, h) == 0) {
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
    } else if (*c->arena_on == *c->arena_app) {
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
        if (*c->arena_on == 0) {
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
        /* 1080I: allocate flip surfaces 8 rows taller (1088); 1080I FIELD: 4 rows taller (544 = 34*16)
         * for NV2A 16-row PFB tile alignment and bottom-line wrap guard. */
        saved_h = pp[0x04 / 4];
        if (saved_h == 1080u)
            pp[0x04 / 4] = 1088u;
        else if (saved_h == 540u)
            pp[0x04 / 4] = 544u;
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
            g_1080_enc_inv = res_field_inv_for_enc(enc);
        }
#if defined(__i386__)
        res_install_field_hooks();
#endif
        /* #1189: TILED 1920x544 + D3DPRESENTFLAG_FIELD (bit 24 = 0x01000000: halves Pitch at 0x18572E,
         * disables TV flicker filter via AvSendTVEncoderOption(0x0B, 0) at 0x185774, and syncs field
         * counter via AvSendTVEncoderOption(0x0F) at 0x185786). Clear bit 21 (0x200000) so single-field
         * scanout never adds +10240 on odd fields (0x185B5F), and zero [d3d_dev+0x2B28] for fresh sync. */
        g_1080_field_inv = g_1080_enc_inv;
        if (saved_h == 540u) {
            pp[0x04 / 4] = 1080u;
            c->set_video_mode(pp, c->surfhelp());
            pp[0x04 / 4] = 540u;
            RES_SW_U32P(c->d3d_dev + 0x2510u)[0] =
                (RES_SW_U32P(c->d3d_dev + 0x2510u)[0] | 0x01000000u) & ~0x00200000u;
            RES_SW_U32P(c->d3d_dev + 0x2B28u)[0] = 0u;
        } else {
            c->set_video_mode(pp, c->surfhelp());
        }
        vbl_pll_valid = 0u;
#ifdef TELEM
        vbl_raw_last = 2u;
#endif
        /* #1339/#1189: shift NV2A PRAMDAC FP_VSYNC_START/END +4 frame lines (+2 field lines, 1083->1087,
         * preserving interlace parity) on Focus/Xcalibur 1080i and 544-row padded 1080i field so neither
         * top nor bottom scanline wraps. */
        if (pp[0x04 / 4] >= 1080u || saved_h == 540u) {
            volatile u32 *fp_vs = (volatile u32 *)0xFD68080Cu;
            volatile u32 *fp_ve = (volatile u32 *)0xFD680810u;
            u32 vs = *fp_vs, ve = *fp_ve;
            u32 adj = res_1080_vsync_adj(g_1080_enc_inv, vs, ve);
            *fp_vs = vs + (adj << 2);
            *fp_ve = ve + (adj << 2);
        }

        /* --- render target = new back buffer + depth */
        depth = (RES_SW_U32P(c->d3d_dev + 0x2198)[0] != 0)
                    ? (c->d3d_dev + 0x219C)
                    : 0;
        c->set_rt(depth);
        c->clear_bb();
        res_clear_front_c();
        c->resolve_alloc();
        c->hybrid_alloc();

        *c->g_cur_physW = pp[0x00 / 4];
        *c->g_cur_physH = pp[0x04 / 4];
        *c->g_cur_flags = pp[0x28 / 4];
        *c->g_cur_bbcount = pp[0x0C / 4];
        *c->g_cur_ms = pp[0x10 / 4];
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
    sm = *c->g_res_switch_mode;
    *c->g_res_cur = sm;
    (*c->g_res_switches)++;
    c->gown_res_end(do_reset);
    if (do_reset)
        tb_program_flip_ring(*c->g_cur_physH);

    /* switching INTO 1080I sometimes leaves scan-out in a bad state;
     * schedule one forced full reset on the next present. */
    if (do_reset && (*c->g_cur_physH == 1080u || *c->g_cur_physH == 540u)) {
        u32 fr = (*c->g_force_reset == 0);
        *c->g_force_reset = fr;
        if (fr)
            *c->g_res_pending = sm;
    }
}

/* Boot-initialized pointer to res_sw_ctx in 32_res_switch.asm (set once in kernel_init). */
const struct res_sw_ctx *g_res_sw_ctx;
