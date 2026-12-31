/* gpu_ctx.c - (1): save / restore of Halo's D3D state around a mod GPU pass (#included by occ.c, both
 * release and dev builds; in normal play called by seam.c and other mod GPU passes).
 *
 * Usage (cdecl, from C or asm):  static struct gpu_ctx c;  gpu_ctx_save(&c);  ... our pass ...  gpu_ctx_restore(&c);
 * Every save must be followed by exactly one restore (the save holds references on the bound resources).
 *
 * Snapshot: render target + depth (dev+0x40C / 0x410), viewport (dev+0xB00), D3D's
 * vertex shader object / handle (dev+0x470 / 0x474), pixel shader handle (dev+0x414) and the embedded handle + def
 * pointer (dev+0x464 / 0x468 / 0x46C), texture-shader modes (dev+0x420), textures stages 0-3 (dev+0xBA0), the
 * texture-stage block 0x18F180 (4 x 32), the render-state shadow 0x18F380 (0x90), stream sources 0-15 (0x18F5C0) and
 * indices (dev+0x47C / 0x478), VS constants hw 0..3 (the mod mirror g_vsm, below), Halo's current vertex shader (word
 * 0x1F9128) and its three cache flags (0x1F912E / 36 / 3E).
 *
 *  the mod creates the device PUREDEVICE (CreateDevice 0x40 -> 0x50, dev+0xC = 0x12 on HW), and D3D then
 * skips two shadows: SetVertexShaderConstant's copy into 0x1904C0 (0x183FB5) and SetPixelShader's copy of the def into the
 * render-state shadow rs 0..56 + 0x18F550 (0x184204). (1) hw 0..7 come from g_vsm, the copy vsm_hook (40_gpu_timing.asm,
 * PATCH_D32 at 0x7E40B) takes of every upload by 0x7E2F0, the only writer of hw 0..7 (an empty shadow would make restores
 * resend zeros). (2) Under PUREDEVICE the rs 0..56 shadow is not what the GPU holds (Halo's >= 6-stage materials go through
 * SetPixelShaderProgram, whose copy is skipped), so the restore never pushes rs 0..56 from it: step 1 re-issues Halo's def
 * (every PS register it owns), rs 0..56 / 0x74 are written back to the shadow only.
 *
 * Restore order (AA1 r2 §8): targets; 1 pixel shader (SetPixelShaderProgram with Halo's def); 2 texture-shader
 * modes; 3 bump matrices (TSS 22..27, after the PS: their NV slot depends on it); 4 textures + the other stage
 * states; 5 render states 0..0x8F through SetRenderStateNotInline 0x1820F0 (only those that differ; rs 8 / 9
 * shadow only and D3D's fog flush re-armed while it owns the final combiner); viewport;
 * 6 hw 0..3, D3D's shader (as D3D's own restore 0x184FE0 does), clear Halo's three cache flags, reselect
 * Halo's current shader; then stream sources / indices; then the references taken by the save are dropped.
 * Vertex-shader end state: dev+0x470 / 0x474 as saved (SetVertexShader(saved handle)); a cached current shader is
 * re-uploaded at its cache slot and started with Select(handle 0, slot), so D3D's handle stays put and only that
 * cache entry is marked loaded; hw 0..3 are always re-sent. If D3D's saved shader is not a program (handle 0 / an
 * FVF: fixed function or passthrough), Halo's word is set to -1 so its next select reloads.
 *
 * CONTRACT for a pass between save and restore (not restored, so must not be touched): fixed-function transforms
 * (SetTransform / lights), VS constants hw >= 4, raw pushes of state that has a D3D shadow (bypassing the setters),
 * scissors / other state outside the lists above; and no Present / BlockUntilIdle-style D3D calls in between.
 * Pixel shaders of a pass go through gpu_ps_program (explicit final combiner, ), not SetPixelShaderProgram.
 * Stencil (rs 0x7C etc.) ends exactly as saved, so Halo's stencil-mode cache word 0x1FB608 stays truthful.
 *
 * All through Halo's D3D setters. Direct writes only where there is no setter: Halo's cache words 0x1F9128 /
 * 0x1F912E.. (no D3D state; Halo's own selector writes them the same way) and dev+0x464..0x46C when the saved pixel
 * shader is not the embedded handle (SetPixelShader(h) leaves that def pointer at whatever our pass set). */
#define GC_STD            __attribute__((stdcall))
#include "gpu_preempt.h"
#pragma GCC push_options
#pragma GCC optimize("Os")

#define GC_FAST           __attribute__((fastcall))            /* ECX, EDX = the first two arguments; the callee pops the rest (ui_menu.c: the engine event table's targets) */
#define GC_DEV            0x18F800u
#define GC_D(o)           (*(volatile u32 *)(GC_DEV + (o)))
#define GC_TSS            ((volatile u32 *)0x18F180)              /* [stage * 32 + idx] */
#define GC_RS             ((volatile u32 *)0x18F380)              /* [idx], 0x00..0x8F */
#define GC_STRM           ((volatile u32 *)0x18F5C0)              /* [s * 3]: +0 stride, +2 vertex buffer */
#define GC_PURE           (GC_D(0xC) & 0x10u)                     /* PUREDEVICE: D3D skips its VS-constant / PS-def shadows */
#define GC_HALO_VS        (*(volatile s16 *)0x1F9128)             /* Halo's current shader (0x658D0) */
#define GC_HALO_CACHE     0x1F912Cu                               /* 3 x 8: s16 shader, u8 loaded, u32 slot (+4) */
#define GC_HALO_HANDLE(s) (*(const u32 *)(0x1F91E8u + 16u * (u32)(s)))
#define GC_EMB_PS         (GC_DEV + 0x464u)                       /* SetPixelShaderProgram's embedded handle */

#define GC_ADDREF         ((u32 (GC_STD *)(u32))0x184990)
#define GC_RELEASE        ((u32 (GC_STD *)(u32))0x1849D0)
#define GC_SETRT          ((void (GC_STD *)(u32, u32))0x1812C0)
#define GC_SETVIEWPORT    ((void (GC_STD *)(const u32 *))0x1817F0)
#define GC_SETTEXTURE     ((void (GC_STD *)(u32, u32))0x181950)
#define GC_SETPS          ((void (GC_STD *)(u32))0x184070)
#define GC_SETPSPROGRAM   ((void (GC_STD *)(u32))0x184030)
#define GC_SETTEXMODES    ((void (GC_STD *)(u32))0x182070)
#define GC_SETTSS         ((void (GC_STD *)(u32, u32, u32))0x182800)
#define GC_SETRS          ((void (GC_STD *)(u32, u32))0x1820F0)
#define GC_SETVS          ((void (GC_STD *)(u32))0x183EB0)
#define GC_LOADVS         ((void (GC_STD *)(u32, u32))0x183B60)
#define GC_SELECTVS       ((void (GC_STD *)(u32, u32))0x183BC0)
#define GC_SETVSCONST     ((void (GC_STD *)(s32, const void *, u32))0x183F90)
#define GC_SETSTREAM      ((void (GC_STD *)(u32, u32, u32))0x183AD0)
#define GC_SETINDICES     ((void (GC_STD *)(u32, u32))0x181B30)

/* With no pixel shader (SetPixelShader(NULL)) these PS render states do not drive the GPU and their shadow is not
 * what the GPU holds: the FF combiner flush 0x1860B0 (dirty 0x8, armed by SetPixelShader(NULL)) pushes 0x260 / 0xAA0 /
 * 0xAC0 / 0x1E40 / 0x1E60 (rs 0..7, 26..41, 45..53) at the next draw, TEXTUREFACTOR 0x182310 fills 0xA60 x16 (rs 10..25)
 * and SetPixelShader(NULL) sends 0x1E78 = 0x210000 (rs 56). Re-sending the saved shadow would overwrite them. */
/* rs 54 (0x1D90) is the def's texture-mode word copied by SetPixelShader, never pushed by D3D: shadow only too. */
/* rs 8 / 9 (final combiner, NV 0x288 / 0x28C) belong to D3D's fog flush 0x1864B0 (dirty 0x40) whenever no pixel
 * shader is set or the set one has no final combiner (dev+0x418 = def ABCD | EFG = 0): it pushes 0xC + 2 * (rs 0x5D != 0)
 * / 0x1C80 (fog off) or the fog variant, and the rs 8 / 9 shadow is then not what the GPU holds. SetPixelShader(NULL)
 * re-arms the flush only when the previous def had a final combiner, so the restore re-arms it itself. */
#define GC_FC_FOG(ps)     (!(ps) || !GC_D(0x418))
#define GC_FF_OWNED(i)    ((i) < 8u || ((i) >= 10u && (i) <= 41u) || ((i) >= 45u && (i) <= 53u) || (i) == 56u)
#define GC_NSTAGE         4u
#define GC_NRS            0x90u
#define GC_NSTREAM        16u
#define GC_NVSC           4u                  /* VS constant rows saved: hw 0..3 (c-96..c-93; spec: 0/1 for the
                                                 * passthrough, 0..3 for shader 0 = option 1, RE §2f) */

struct gpu_ctx {
    u32 rt, z;                                /* dev+0x40C / 0x410 (referenced) */
    u32 vp[6];                                /* dev+0xB00 */
    u32 vs_obj, vs_h;                         /* dev+0x470 / 0x474 */
    u32 ps_h, ps_emb[3], ps_texmodes;         /* dev+0x414, 0x464..0x46C, 0x420 */
    u32 tex[GC_NSTAGE];                       /* dev+0xBA0 (referenced) */
    u32 tss[GC_NSTAGE][32];
    u32 rs[GC_NRS];
    u32 strm[GC_NSTREAM][2];                  /* stride, vertex buffer (referenced) */
    u32 ib, ibase;                            /* dev+0x47C / 0x478 (referenced) */
    u32 vsc[GC_NVSC][4];
    s32 halo_vs;                              /* word 0x1F9128 (sign-extended; -1 = none) */
    u8 halo_loaded[3];
};
struct gpu_vsk { s32 halo_vs; u32 vsc[8]; };  /* at D3D save / restore sites: Halo's shader word, hw 0 / 1 */

/* written by vsm_hook (asm, every flavour) on each 0x7E2F0 upload; read here and (stage 1) by SEAM. g_vsm = the last
 * upload = what the GPU holds in hw 0..7 (no other writer); g_vsm_win = the last (-1, -1) upload of window 0 outside
 * the mirror pass (window begin 0x801C2); g_vsm_inf = {z0, z1 (float bits) of the last call, window words 0x2FC6C0, calls}. */
u32 g_vsm[8][4], g_vsm_win[8][4], g_vsm_inf[4];

/* #1382: Single authorized SetVertexShaderConstant wrapper so g_vsm[0..7] (hw c0..c7 = D3D -96..-89)
 * stays bit-identical to NV2A hardware across gpu_preempt and gpu_ctx save/restore. */
__attribute__((target("general-regs-only"))) void gpu_vsc_set(s32 reg, const void *data, u32 count)
{
    const u32 *src = (const u32 *)data;
    u32 i;
    if (src && count) {
        for (i = 0u; i < count; i++) {
            s32 hw = reg + 96 + (s32)i;
            if (hw >= 0 && hw < 8) {
                g_vsm[hw][0] = src[i * 4u + 0u];
                g_vsm[hw][1] = src[i * 4u + 1u];
                g_vsm[hw][2] = src[i * 4u + 2u];
                g_vsm[hw][3] = src[i * 4u + 3u];
            }
        }
    }
    GC_SETVSCONST(reg, data, count);
}

static __attribute__((noinline)) void gc_ref_all(const struct gpu_ctx *c, u32 (GC_STD *fn)(u32))
{
    u32 s;
    if (c->rt) fn(c->rt);
    if (c->z) fn(c->z);
    for (s = 0; s < GC_NSTAGE; s++) if (c->tex[s]) fn(c->tex[s]);
    for (s = 0; s < GC_NSTREAM; s++) if (c->strm[s][1]) fn(c->strm[s][1]);
    if (c->ib) fn(c->ib);
}

void gpu_ctx_save(struct gpu_ctx *c)
{
    u32 i, s;
    c->halo_vs = GC_HALO_VS;                  /* before anything of ours touches D3D */
    memcpy(c->vsc, g_vsm, sizeof c->vsc);
    c->rt = GC_D(0x40C); c->z = GC_D(0x410);
    for (i = 0; i < 6; i++) c->vp[i] = GC_D(0xB00 + 4 * i);
    c->vs_h = GC_D(0x474);
    c->ps_h = GC_D(0x414); c->ps_texmodes = GC_D(0x420);
    for (i = 0; i < 3; i++) c->ps_emb[i] = GC_D(0x464 + 4 * i);
    for (s = 0; s < GC_NSTAGE; s++) {
        c->tex[s] = GC_D(0xBA0 + 4 * s);
        for (i = 0; i < 32; i++) c->tss[s][i] = GC_TSS[s * 32 + i];
    }
    for (i = 0; i < GC_NRS; i++) c->rs[i] = GC_RS[i];
    for (s = 0; s < GC_NSTREAM; s++) { c->strm[s][0] = GC_STRM[s * 3]; c->strm[s][1] = GC_STRM[s * 3 + 2]; }
    c->ib = GC_D(0x47C); c->ibase = GC_D(0x478);
    /* hold references (as D3D's own save 0x184E50 does for RT / Z / texture 0): our pass may unbind them, and an
     * unbound resource without external references would be destroyed by D3D (0x184870) */
    gc_ref_all(c, GC_ADDREF);
}

/* reselect, shared by gpu_ctx_restore and the D3D save / restore sites (gpu_vs_fix). Runs after D3D's
 * own shader (handle vs_h) was set again (SetVertexShader: loaded at slot 0, started at 0). Program slots below clob
 * may have been overwritten since Halo's last select; Halo's cache entries there lose their loaded flag. Halo's current
 * shader cur is started again (re-uploaded at its cache slot if that lies below clob), so Halo's word, its cache flags
 * and the program the GPU runs agree again. */
static __attribute__((noinline)) void gc_vs_reselect(s32 cur, u32 vs_h, u32 clob)
{
    u32 k, h, slot, obj = GC_D(0x470);
    s32 kc = -1;
    if (!obj || !(*(volatile u32 *)(obj + 4u) & 4u)) {
        /* D3D's shader is fixed-function / passthrough (program mode 4, or its own program at slot 0): Halo's word was
         * already stale before the save. Reselecting would need Select(handle) (mode 6) and change D3D's shader, so
         * make Halo's next select reload instead (all flags cleared: a cached select would not set program mode). */
        for (k = 0; k < 3; k++) *(volatile u8 *)(GC_HALO_CACHE + 2u + 8u * k) = 0;
        if (cur >= 0) GC_HALO_VS = -1;
        return;
    }
    for (k = 0; k < 3; k++) {
        if (*(volatile u32 *)(GC_HALO_CACHE + 4u + 8u * k) < clob) *(volatile u8 *)(GC_HALO_CACHE + 2u + 8u * k) = 0;
        if (cur >= 0 && *(volatile s16 *)(GC_HALO_CACHE + 8u * k) == cur) kc = (s32)k;
    }
    if (cur < 0) return;
    h = GC_HALO_HANDLE(cur);
    if (kc >= 0) {                                             /* cached: Halo's own path, at its slot */
        k = (u32)kc;
        slot = *(volatile u32 *)(GC_HALO_CACHE + 4u + 8u * k);
        if (!*(volatile u8 *)(GC_HALO_CACHE + 2u + 8u * k) && (slot != 0 || h != vs_h))
            GC_LOADVS(h, slot);                                /* (already at slot 0 when it was D3D's shader) */
        GC_SELECTVS(0, slot);                                  /* handle 0: start = slot, dev+0x470 / 0x474 kept */
        *(volatile u8 *)(GC_HALO_CACHE + 2u + 8u * k) = 1;
    } else if (h != vs_h) {
        /* not cached and D3D's last shader is not Halo's (Halo's word was already stale before the save): make
         * Halo's next select reload instead of trusting slot 0 */
        GC_HALO_VS = -1;
    }
}

/* at the sites that bracket a D3D copy with D3D's own save / restore 0x184E50 / 0x184FE0 (msaa_resolve,
 * hy_upscale, shot_gpu_copy): the minimal part of the recipe; everything else stays D3D's restore (cdecl, from asm
 * through the VSK_KEEP / VSK_FIX macros). gpu_vs_keep before the save; gpu_vs_fix after the restore. Between them only
 * D3D's AA copy (setup 0x184D80 + quad 0x185100: its XYZRHW passthrough, slots 0..11 + hw c0 / c1 unshadowed) or a
 * Clear may run. The restore did SetVertexShader(dev+0x474) (n instructions at slot 0) and reloaded slots 0..11 from
 * its saved program shadow, so slots >= max(12, n) are untouched: cache entries there keep their flags, and Halo's
 * current shader is re-uploaded only if its slot lies below. hw 0 / 1 (Halo's c-96 / c-95, clobbered by the
 * passthrough) are re-sent from the g_vsm copy while D3D's shader is a program (a passthrough's own c0 / c1 were just
 * re-sent by the restore; fixed function does not use them). */
void gpu_vs_keep(struct gpu_vsk *k)
{
    k->halo_vs = GC_HALO_VS;
    memcpy(k->vsc, g_vsm, sizeof k->vsc);
}
void gpu_vs_fix(const struct gpu_vsk *k)
{
    u32 obj = GC_D(0x470), n = 12;
    if (obj && (*(volatile u32 *)(obj + 4u) & 4u)) {
        GC_SETVSCONST(-96, k->vsc, 2);
        if (*(volatile u32 *)(obj + 0x10u) > n) n = *(volatile u32 *)(obj + 0x10u);
    }
    gc_vs_reselect(k->halo_vs, GC_D(0x474), n);
}

/* (mod side): SetPixelShaderProgram for a mod pixel-shader def, always with an explicit final combiner. A def
 * without one (PSFinalCombinerInputs ABCD = EFG = 0) would leave 0x288 / 0x28C to the fog flush, i.e. to Halo's fog /
 * specular state (Hardware constraint: r0 + a stale v1); it gets out = r0 written into it (ABCD 0x0C,
 * EFG 0x1C80 = G r0.alpha, clamp sum; HW-verified 256 / 256), once: the def must be the caller's own (writable) copy.
 * Every mod pass sets its pixel shaders through this, never SetPixelShaderProgram directly. */
void gpu_ps_program(u32 *def)
{
    if (!(def[8] | def[9])) { def[8] = 0x0000000Cu; def[9] = 0x00001C80u; }
    GC_SETPSPROGRAM((u32)def);
}

void gpu_ctx_restore(const struct gpu_ctx *c)
{
    u32 i, s, fog, pure = GC_PURE;
    if (GC_D(0x40C) != c->rt || GC_D(0x410) != c->z) GC_SETRT(c->rt, c->z);
    /* 1. pixel shader: re-issued with Halo's own def (SetPixelShader(dev+0x464) would apply OUR def) */
    if (c->ps_h == GC_EMB_PS) GC_SETPSPROGRAM(c->ps_emb[2]);
    else {
        GC_SETPS(c->ps_h);
        for (i = 0; i < 3; i++) GC_D(0x464 + 4 * i) = c->ps_emb[i];
    }
    /* 2. texture-shader modes (dev+0x420 + shadow rs 0x74; PUREDEVICE: that shadow is not owned by D3D; restore it as found) */
    GC_SETTEXMODES(c->ps_texmodes);
    if (pure) GC_RS[0x74] = c->rs[0x74];
    /* 3. bump matrices / luminance (immediate; NV slot = stage with a PS, stage + 1 without): always re-sent */
    for (s = 0; s < GC_NSTAGE; s++)
        for (i = 22; i <= 27; i++) GC_SETTSS(s, i, c->tss[s][i]);
    /* 4. textures and the other stage states (deferred ones reach the GPU at Halo's next draw) */
    for (s = 0; s < GC_NSTAGE; s++) {
        if (GC_D(0xBA0 + 4 * s) != c->tex[s]) GC_SETTEXTURE(s, c->tex[s]);
        for (i = 0; i < 31; i++)
            if ((i < 22 || i > 27) && GC_TSS[s * 32 + i] != c->tss[s][i]) GC_SETTSS(s, i, c->tss[s][i]);
    }
    /* 5. render states, all of 0..0x8F (0..9 included), through the normal setter; 0x74 is restored in step 2. while the
     * fog flush owns the final combiner (GC_FC_FOG, after step 1), rs 8 / 9 are shadow only and the flush is re-armed by
     * re-setting FOGENABLE (deferred, dirty 0x40): Halo's next draw recomputes 0x288 / 0x28C from Halo's own fog /
     * specular states, as D3D does. With a final combiner in Halo's def, 8 / 9 are pushed as before.
     * under PUREDEVICE rs 0..56 (the PS def's states) are shadow only too: the shadow there is not what the GPU
     * holds (SetPixelShader skipped its copy), and step 1 already pushed every PS register Halo's def owns. */
    fog = GC_FC_FOG(c->ps_h);
    for (i = 0; i < GC_NRS; i++)
        if (i != 0x74 && GC_RS[i] != c->rs[i]) {
            if (i == 54u || (pure && i < 57u) || (!c->ps_h && GC_FF_OWNED(i)) || (fog && i - 8u < 2u)) GC_RS[i] = c->rs[i];   /* shadow only */
            else {
                u32 v = c->rs[i];
                if (i == 57u) v = gpu_zfunc_sanitize(v); /* #1484: never forward 0 to NV097 0x0354 */
                GC_SETRS(i, v);
            }
        }
    if (fog) GC_SETRS(0x52, c->rs[0x52]);
    GC_SETVIEWPORT(c->vp);                                     /* (SetRenderTarget resets it to the full surface) */
    /* 6. vertex-shader recipe */
    GC_SETVSCONST(-96, c->vsc, GC_NVSC);                       /* hw 0..3, always (before the shader: a passthrough redoes c0/c1) */
    GC_SETVS(c->vs_h);                                         /* D3D's own shader, also 0 / an FVF (Halo: 0xD4F54 sets 0) */
    gc_vs_reselect(c->halo_vs, c->vs_h, 136u);                 /* our pass may have loaded anything anywhere */
    for (s = 0; s < GC_NSTREAM; s++)
        if (GC_STRM[s * 3] != c->strm[s][0] || GC_STRM[s * 3 + 2] != c->strm[s][1]) GC_SETSTREAM(s, c->strm[s][1], c->strm[s][0]);
    if (GC_D(0x47C) != c->ib || GC_D(0x478) != c->ibase) GC_SETINDICES(c->ib, c->ibase);
    /* drop the save's references (everything is bound again, so none reaches zero) */
    gc_ref_all(c, GC_RELEASE);
}
#pragma GCC pop_options
