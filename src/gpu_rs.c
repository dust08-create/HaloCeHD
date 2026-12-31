#ifndef H7_TFL_HOSTTEST
/* Render-state/pixel-shader encodings and stage helper shared by seam.c and
 * burst.c, included by occ.c in every flavour. */
#define TF_SETRT          ((void (GC_STD *)(u32, u32))0x1812C0)
#define TF_BB             (GC_DEV + 0x2150u)
#define TF_TEMP           (*(volatile u32 *)0x2E35A4)              /* hybrid temp (dynamic resolution / 480P WIDE) */
#define TF_MSTYPE         (*(volatile u32 *)0x18F598)              /* render state 0x86 shadow */
#define TF_WINP           ((volatile const s16 *)0x2FC6C0)         /* +0 mirror pass, +2 window index */
#define TF_PLAYERS        (*(volatile const u32 *)0x2FAD20)        /* players_globals: local player count word +0x24 */
static struct gpu_ctx tf_ctx;
/* the bump-matrix limit (/ 64 hard-lock the console; r3 §1.2 rule 2): no mod pass sets one now; never >= 8 */
#define TF_MMAX           4
_Static_assert(TF_MMAX <= 4 && TF_MMAX < 8, "AA1 bump matrices: |m| <= 4 (BUG-020)");
/* render states (Halo's numbering) and values (NV2A encodings) */
#define TF_RS_ZFUNC       57u
#define TF_RS_AFUNC       58u
#define TF_RS_ABLEND      59u
#define TF_RS_ATEST       60u
#define TF_RS_AREF        61u
#define TF_RS_SRCBLEND    62u
#define TF_RS_DSTBLEND    63u
#define TF_RS_ZWRITE      64u
#define TF_RS_CWRITE      67u
#define TF_RS_BLENDOP     74u
#define TF_RS_FOG         0x52u
#define TF_RS_ZEN         0x7Bu
#define TF_RS_SEN         0x7Cu
#define TF_RS_CULL        0x7Fu
#define TF_RS_OCULL       0x8Bu
#define TF_RS_SCULL       0x8Cu
#define TF_CMP_LESSEQUAL  0x203u
#define TF_CMP_GREATER    0x204u
#define TF_CMP_ALWAYS     0x207u
/* #1484: NV097_SET_DEPTH_FUNC (0x0354) valid range is D3DCMP_NEVER..ALWAYS (0x0200..0x0207).
 * Clamping out-of-range/zero shadow values to LESSEQUAL prevents PGRAPH ERROR int3 @ 0x0018a760. */
static inline u32 gpu_zfunc_sanitize(u32 v)
{
    return ((v - 0x0200u) <= 7u) ? v : TF_CMP_LESSEQUAL;
}
#define TF_BL_SRCALPHA    0x302u
#define TF_BL_INVSRCALPHA 0x303u
#define TF_BOP_ADD        0x8006u
#define TF_CW_RGB         0x00010101u
/* pixel-shader encoding (d3d8types: PS_REGISTER_*, PS_INPUTMAPPING_*, PS_CHANNEL_ALPHA, PS_COMBINEROUTPUT_*) */
#define TF_ZERO 0x0u
#define TF_C0   0x1u
#define TF_T0   0x8u
#define TF_T1   0x9u
#define TF_T2   0xAu
#define TF_T3   0xBu
#define TF_R0   0xCu
#define TF_R1   0xDu
#define TF_INV  0x20u                 /* UNSIGNED_INVERT */
#define TF_EXPN 0x40u                 /* EXPAND_NORMAL */
#define TF_HBN  0x80u                 /* HALFBIAS_NORMAL */
#define TF_ONE  (TF_ZERO | TF_INV)
#define TF_HALF (TF_ZERO | 0xA0u)     /* HALFBIAS_NEGATE of zero = 0.5 */
#define TF_IN(a, b, c, d)     ((u32)(a) << 24 | (u32)(b) << 16 | (u32)(c) << 8 | (u32)(d))
#define TF_OUT(ab, cd, s, f)  ((u32)(f) << 12 | (u32)(s) << 8 | (u32)(ab) << 4 | (u32)(cd))
#define TF_DOTAB 0x02u
#define TF_DOTCD 0x01u
#define TF_SHL2  0x20u
#define TF_CNT(n)         ((n) | 0x11000u)                         /* + UNIQUE_C0 | UNIQUE_C1 */
#define TF_TM2D(n)        ((n) >= 4 ? 0x8421u : (n) == 2 ? 0x21u : 1u)   /* PROJECT2D on stages 0..n-1 */
#define TF_LUMA           0x004D961Cu                              /* 77 / 150 / 28 (sum 255 = 1.0) */
#define TF_FC_EFG_R0A     0x00001C80u                              /* final G = r0.alpha, clamp sum */

struct tfps { u32 ain[8], fabcd, fefg, c0[8], c1[8], aout[8], rin[8], cmp, fc0, fc1, rout[8], cnt, tmodes, dmap, itex,
              c0m, c1m, fcc; };       /* D3DPIXELSHADERDEF, 0xF0 bytes; TEXMODE_ADJUST (fcc 0x100) deliberately 0 */
_Static_assert(sizeof(struct tfps) == 0xF0, "D3DPIXELSHADERDEF is 0xF0 bytes");

#pragma GCC push_options
#pragma GCC optimize("Os")
static void tf_stage(u32 s, u32 tex, u32 filt)
{
    GC_SETTEXTURE(s, tex);
    GC_SETTSS(s, 0, 2); GC_SETTSS(s, 9, 0); GC_SETTSS(s, 28, s);             /* COLOROP 2 (no FF bump op), TTF 0, TCI */
    GC_SETTSS(s, 10, 3); GC_SETTSS(s, 11, 3); GC_SETTSS(s, 12, 3);           /* CLAMP */
    GC_SETTSS(s, 13, filt); GC_SETTSS(s, 14, filt); GC_SETTSS(s, 15, 0);     /* mag / min, no mips */
    GC_SETTSS(s, 19, 0); GC_SETTSS(s, 20, 0); GC_SETTSS(s, 21, 0);           /* COLORKEYOP, COLORSIGN, ALPHAKILL */
}
#pragma GCC pop_options
#endif /* !H7_TFL_HOSTTEST */

/* TEXTURE FILTER (#1124/#1286/#1353/#1374): D3D deferred texture-stage states (0x18F180 + stage * 0x80,
 * verified re asm 0x1862B0: MAGFILTER 13, MINFILTER 14, MIPFILTER 15, MIPMAPLODBIAS 16, MAXANISOTROPY 18).
 * Applies manual ANISO (OFF/2X/4X/8X) on stage 0 for swizzled 2D non-cube mipmapped (>1 mip) textures.
 * Swapped in only around flush and restored after.
 * Integer only (general-regs-only): asm hooks save no XMM state. */
#include "texfilter_modes.h"
#ifndef H7_TFL_HOSTTEST
#define TFL_GRO           __attribute__((target("general-regs-only"), optimize("Os")))
#define TFL_REG           __attribute__((regparm(2)))
#define TFL_STD           GC_STD
#define TFL_TSS(s)        ((volatile u32 *)(0x18F180u + (s) * 0x80u))
#define TFL_DEVTEX(s)     (*(volatile const u32 *)((u32)(GC_DEV) + 0xBA0u + (s) * 4u))
#define TFL_DIRTY         (*(u32 *)((u32)(GC_DEV) + 8u))
#define TFL_DEV_LODBIAS   (*(volatile u32 *)((u32)(GC_DEV) + 0x50Cu)) /* re 0x1863c5: fadd [edx+0x50c] */
#define TFL_ATEST_ON()    (GC_RS[TF_RS_ATEST] != 0u)
#define TFL_WATER_DRAW(g) ((void (GC_STD *)(void *))0x00064F90u)(g)
typedef u32 tfl_ptr_t;
#else
#define TFL_GRO
#define TFL_REG
#define TFL_STD
#ifndef TFL_ATEST_ON
#define TFL_ATEST_ON()    (0u)
#endif
#ifndef TFL_WATER_DRAW
#define TFL_WATER_DRAW(g) ((void)(g))
#endif
#endif
extern u32 g_res_cur;                                         /* #1393: 0..8 mode index (DynRes 6 != Field 7/8) */
tfl_rung_t g_tfl_cur = { 1u, 1u, 1u, 1u };                    /* active target descriptor (pf_ov.c reads; stock = 1X TRI) */
u8         g_tfl_eff;                                         /* 0 = stock bypass; 1 = apply g_tfl_cur */
u8         g_tfl_need_settex;                                 /* 1 when Stage 0/1 eligibility transitions must dirty */
static u32 tfl_save[3];                                       /* stage 0: min(14), aniso(18), mip(15) */
static u32 tfl_dev_bias_save;                                 /* saved GC_DEV+0x50C global LOD bias bits */
static u32 tfl_s1_bias_save;                                  /* #1393: saved Stage-1 d[16] MIPMAPLODBIAS bits */
static u8  tfl_elig0;
static u8  tfl_elig1;
static u8  tfl_mod_mask;

/* #1393: check whether current (rb, tier, a) needs hook active (zero overhead on pure 720p stock 1X) */
static inline u8 tfl_mode_active(u32 a, u32 tier)
{
    u32 rb = (u32)tfl_res_bucket(g_res_cur);
    u32 any = (a > 1u) | (g_tfl_bias[rb][TFL_CLS_BASE][tier] != 0u) |
              (g_tfl_bias[rb][TFL_CLS_ATEST][tier] != 0u) |
              (g_tfl_s1_delta[rb][tier] != 0u);
    return (u8)any;
}

/* Sync g_tfl_cur / g_tfl_eff from manual ANISO rung 0..3 (1X..8X via rungs 3..0). */
void tfl_sync_rung(u8 rung)
{
    if (rung >= TFL_RUNG_COUNT) rung = TFL_RUNG_STOCK;
    g_tfl_cur = g_tfl_rungs[rung];
    g_tfl_eff = tfl_mode_active((u32)g_tfl_cur.s0, (u32)g_tfl_cur.bias_idx);
    g_tfl_need_settex = (u8)((g_tfl_cur.s0 > 1u) | (g_tfl_s1_delta[tfl_res_bucket(g_res_cur)][g_tfl_cur.bias_idx] != 0u));
}

/* Calibrated texture-filtering cost factor (Q8) for pf.c PQ_TFILT_GPU readout. */
u32 tfl_cur_q8(void)
{
    static const u8 an_q8[5] = { 36u, 36u, 58u, 88u, 124u };
    return (((u32)an_q8[g_tfl_cur.s0] + (u32)an_q8[g_tfl_cur.s1]) >> 1) + (g_tfl_cur.tri ? 18u : 0u);
}

#ifdef H7_TFL_HOSTTEST
/* Hosttest alias matching pf.c's manual set_aniso (0..3 -> rungs 3..0) mapping. */
static inline void tfl_sync_manual(u8 aniso_idx)
{
    tfl_sync_rung((u8)(3u - (aniso_idx & 3u)));
}
#endif

/* 1 if a swizzled (+0x10 Size 0) 2D (dim 2) non-cube mipmapped (>1 level) texture */
static inline u32 tfl_eligible(tfl_ptr_t tex)
{
    const volatile u32 *t = (const volatile u32 *)(uintptr_t)tex;
    u32 f;
    if (!tex || t[4]) return 0u;
    f = t[3];
    return !(f & 4u) && ((f >> 4) & 0xFu) == 2u && ((f >> 16) & 0xFu) > 1u;
}

/* tex_filter_hook, around 0x1862B0 (#1374/#1393): Stage 0 applies AF (2X/4X/8X) + surgical per-mode/class
 * LOD bias via GC_DEV+0x50C; Stage 1 applies exact precomputed (B1 - B0) delta into d1[16] (zero double-add
 * under re 0x1863C5 fadd [edx+0x50c]), all cleanly restored on mode==0. */
TFL_GRO TFL_REG void tfl_flush(u32 mode)
{
    volatile u32 *d;
    u32 a;
    if (!mode) {
        u32 m = tfl_mod_mask;
        tfl_mod_mask = 0u;
        if (m & 1u) {
            d = TFL_TSS(0u);
            d[14] = tfl_save[0];
            d[18] = tfl_save[1];
            d[15] = tfl_save[2];
        }
        if (m & 2u) TFL_DEV_LODBIAS = tfl_dev_bias_save;
        if (m & 4u) TFL_TSS(1u)[16] = tfl_s1_bias_save;
        return;
    }
    tfl_mod_mask = 0u;
    tfl_elig0 = (u8)tfl_eligible(TFL_DEVTEX(0u));
    if (tfl_elig0) {
        d = TFL_TSS(0u);
        if (d[14] == 2u) {                                    /* bilinear minification only; never touch MAGFILTER (13) */
            {
                u32 rb = (u32)tfl_res_bucket(g_res_cur);
                u32 tier = (u32)(g_tfl_cur.bias_idx & 1u);
                u32 atest = (u32)(TFL_ATEST_ON() != 0u);
                u32 bits = g_tfl_bias[rb][atest][tier];
                a = (u32)g_tfl_cur.s0;
                if (a > 1u) {
                    tfl_save[0] = d[14];
                    tfl_save[1] = d[18];
                    tfl_save[2] = d[15];
                    d[14] = 3u;                               /* D3DTEXF_ANISOTROPIC */
                    d[18] = a;                                /* 2..4 (2X/4X/8X) */
                    if (d[15]) d[15] = 2u;                    /* preserve/upgrade Trilinear; never downgrade to BIL */
                    tfl_mod_mask = 1u;
                }
                tfl_dev_bias_save = TFL_DEV_LODBIAS;
                TFL_DEV_LODBIAS = bits;
                tfl_mod_mask |= 2u;
                if (!atest) {
                    tfl_elig1 = (u8)tfl_eligible(TFL_DEVTEX(1u));
                    if (tfl_elig1) {
                        volatile u32 *s1 = TFL_TSS(1u);
                        tfl_s1_bias_save = s1[16];
                        s1[16] = g_tfl_s1_delta[rb][tier];
                        tfl_mod_mask |= 4u;
                    }
                }
            }
        }
    }
}

/* settex_hook (#1374/#1393): Stage 0 & Stage 1 eligibility transitions dirty TFL_DIRTY once. */
TFL_GRO TFL_REG void tfl_settex(tfl_ptr_t tex, u32 stage)
{
    u32 st = stage & 3u;
    if (st == 0u) {
        u8 el = (u8)tfl_eligible(tex);
        if (el != tfl_elig0) { tfl_elig0 = el; TFL_DIRTY |= 0x10u; }
    } else if (st == 1u) {
        u8 el = (u8)tfl_eligible(tex);
        if (el != tfl_elig1) { tfl_elig1 = el; TFL_DIRTY |= 0x10u; }
    }
}

/* #1449: Pin shader_transparent_water (0x64F90, sole caller 0x66510 @0x68266) at stock filtering
 * & 0.0f global LOD bias across all manual AF modes and display modes. water_draw runs up to 4
 * textured passes (0x64A20 RT6 ripple gen on Stages 0..3, base alpha/color on Stage 0, and
 * reflection+ripple using 4-mip swizzled RT6 on Stage 0 + reflection cubemap on Stage 3 with
 * shader+0xE0 Stage-0 MIPMAPLODBIAS). Clearing g_tfl_eff and dirtying TFL_DIRTY bit 0x10 on entry
 * flushes clean stock NV2A registers (preventing prior-draw AF/+bias leakage), and restoring
 * g_tfl_eff + dirtying bit 0x10 on exit re-arms manual AF for the next non-water draw. Zero RAM. */
TFL_GRO void TFL_STD tfl_water_draw(void *group)
{
    u8 saved = g_tfl_eff;
    if (saved) {
        g_tfl_eff = 0u;
        TFL_DIRTY |= 0x10u;
    }
    TFL_WATER_DRAW(group);
    if (saved) {
        g_tfl_eff = saved;
        TFL_DIRTY |= 0x10u;
    }
}

#ifndef H7_TFL_HOSTTEST
/* #55 Wave 1: retired src/asm/36_tex_filter.asm trampolines into owning gpu_rs.c. */
__asm__(".text\n"
        ".globl tex_filter_hook\n"
        "tex_filter_hook:\n"
        "    cmpb $0, g_tfl_eff\n"
        "    je   0x1862B0\n"
        "    pushal\n"
        "    movzbl g_tfl_eff, %eax\n"
        "    call tfl_flush\n"
        "    popal\n"
        "    pushl 4(%esp)\n"
        "    call 0x1862B0\n"
        "    pushal\n"
        "    xorl %eax, %eax\n"
        "    call tfl_flush\n"
        "    popal\n"
        "    ret  $4\n"
        ".globl settex_hook\n"
        "settex_hook:\n"
        "    cmpb $0, g_tfl_need_settex\n"
        "    je   1f\n"
        "    pushal\n"
        "    movl 40(%esp), %eax\n"
        "    movl 36(%esp), %edx\n"
        "    call tfl_settex\n"
        "    popal\n"
        "1:  pushl %ecx\n"
        "    pushl %ebx\n"
        "    movl 12(%esp), %ebx\n"
        "    jmp  0x181956\n");

#include "wldn_p4.c"                    /* #1297/#1337: BSP Pass 4 (0x75C10) lossless sub-1-LSB reflection skip + live-pokable step */
#endif /* !H7_TFL_HOSTTEST */

