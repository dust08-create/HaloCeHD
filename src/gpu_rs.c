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
#define TF_CMP_GREATER    0x204u
#define TF_CMP_ALWAYS     0x207u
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

/* TEXTURE FILTER (ANTI-ALIASING page; was 36_tex_filter.asm, whose hooks now only call these). D3D's deferred
 * texture-stage states (0x18F180 + stage * 0x80, Halo's XDK order: MAGFILTER 13, MINFILTER 14, MIPFILTER 15,
 * MAXANISOTROPY 18): for a stage with a bilinear swizzled 2D texture, TRILINEAR = mip point -> linear; ANISO 2X / 4X
 * = min / mag anisotropic + trilinear. Swapped in only for the flush and restored after it (tfl_flush), so Halo's
 * view is intact. Integer only (general-regs-only): the asm hooks save no XMM state. The entries take their
 * arguments in EAX / EDX (regparm), as the hooks load them. */
#define TFL_GRO           __attribute__((target("general-regs-only"), optimize("Os")))
#define TFL_REG           __attribute__((regparm(2)))   /* called from 36_tex_filter.asm only: EAX, EDX */
#define TFL_TSS(s)        ((volatile u32 *)(0x18F180u + (s) * 0x80u))
#define TFL_DEVTEX(s)     (*(volatile const u32 *)((u32)(GC_DEV) + 0xBA0u + (s) * 4u))   /* device's bound textures */
#define TFL_DIRTY         (*(u32 *)((u32)(GC_DEV) + 8u))      /* device dirty flags (one OR to memory, as the asm) */
static u32 tfl_save[4][4];            /* per stage: mag, min, mip, aniso as Halo set them */
static u8 tfl_elig[4];                /* per stage: eligible at the last flush */

/* 1 if a swizzled (+0x10 Size 0) 2D (format dimensionality 2) non-cube texture */
static TFL_GRO TFL_REG __attribute__((noinline)) u32 tfl_eligible(u32 tex)
{
    const volatile u32 *t = (const volatile u32 *)tex;
    u32 f;
    if (!tex || t[4]) return 0;
    f = t[3];
    return !(f & 4u) && ((f >> 4) & 0xFu) == 2u;
}

/* tex_filter_hook, around the flush: aniso = tf_aniso[(set_texfilt - 1) & 1] (never 0) before it forces the filters in
 * D3D's copy (Halo's mag / min / mip / aniso saved); aniso = 0 after it puts all four stages back to Halo's values */
TFL_GRO TFL_REG void tfl_flush(u32 aniso)
{
    static const u8 idx[4] = { 13, 14, 15, 18 };
    u32 s, k;
    for (s = 0; s < 4; s++) {
        volatile u32 *d = TFL_TSS(s);
        for (k = 0; k < 4; k++)
            if (aniso) tfl_save[s][k] = d[idx[k]]; else d[idx[k]] = tfl_save[s][k];
        if (!aniso) continue;
        tfl_elig[s] = (u8)tfl_eligible(TFL_DEVTEX(s));
        if (!tfl_elig[s] || (d[14] != 2u && d[13] != 2u)) continue;   /* bilinear min or mag only */
        if (d[15] == 1u) d[15] = 2u;                                   /* mip POINT -> LINEAR (trilinear) */
        d[13] = 3u; d[14] = 3u;                                        /* D3DTEXF_ANISOTROPIC */
        d[18] = aniso;
    }
}

/* settex_hook (override active): re-run the filter flush only when this stage's eligibility changes */
TFL_GRO TFL_REG void tfl_settex(u32 tex, u32 stage)
{
    if (tfl_eligible(tex) != tfl_elig[stage & 3u]) TFL_DIRTY |= 0x10u;
}

