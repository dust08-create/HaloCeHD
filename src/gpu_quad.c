/* gpu_quad.c - (5): screen-space quad through D3D's immediate-mode Begin / SetVertexData / End (#included by
 * occ.c after gpu_span.c, every flavour since ); callers: seam_ctr.c (the contrast downsample, every flavour) and
 * burst.c (TELEM only).
 *
 * Halo's D3D has no DrawVerticesUP (AA1 r2 §2); it has Begin 0x1846C0 (flushes the deferred state 0x187330, pushes
 * SET_BEGIN_END 0x17FC = type, dev+0xC |= 0x800), SetVertexData2f 0x184540 (SET_VERTEX_DATA2F_M 0x1880 + 8 reg),
 * SetVertexData4f 0x184580 (reg -1: SET_VERTEX4F 0x1518, which emits the vertex; else 0x1A00 + 16 reg) and End
 * 0x184700 (0x17FC = 0, deferred fence, clears dev+0xC 0x1800). Each call reserves its own space (StartPush).
 *
 *   gquad_fvf(ntc)                    SetVertexShader(D3DFVF_XYZRHW | ntc << 8): D3D's passthrough program (slots
 *                                     0..11, hw c0 / c1 = screen scale / offset; RE §2f). Call it inside a
 *                                     gpu_ctx_save / gpu_ctx_restore bracket: the restore puts hw 0..3 and Halo's
 *                                     vertex shader back (recipe).
 *   int gquad_draw(xy, z, ntc, tc)    one quad: xy = {x0, y0, x1, y1} in screen pixels (XYZRHW, rhw 1), z the depth
 *                                     (0..1 of the viewport range), ntc = 0..4 texcoord sets, tc = ntc x {u0, v0, u1,
 *                                     v1} (texel units for linear textures, 0..1 for swizzled ones). Vertices in the
 *                                     order (x0,y0) (x1,y0) (x1,y1) (x0,y1), set t on TEXCOORDt = v9 + t, position
 *                                     last per vertex (it emits the vertex). Drawn as a 4-vertex TRIANGLEFAN (7) like
 *                                     the mod's sky rects (46_sky.asm, HW-proven): the caller sets CULLMODE NONE (or
 *                                     the matching winding). Returns 0 (nothing pushed) for ntc > 4.
 * Both are D3D calls: never call them inside a gpu_push.c group (push_begin .. push_end).
 * The SET_VERTEX_DATA methods leave the NV2A's inline attribute values changed (not D3D state, no shadow; D3D's own
 * Present / copy quads do the same): Halo's draws feed every attribute their shaders read from vertex arrays. */
#ifdef TELEM
#define GQ_BEGIN          ((void (GC_STD *)(u32))0x1846C0)
#pragma GCC push_options
#pragma GCC optimize("Os")

#define GQ_V2F            ((void (GC_STD *)(s32, float, float))0x184540)
#define GQ_V4F            ((void (GC_STD *)(s32, float, float, float, float))0x184580)
#define GQ_END            ((void (GC_STD *)(void))0x184700)
#define GQ_TRIANGLEFAN    7u
#define GQ_TEXCOORD0      9

void gquad_fvf(u32 ntc)
{
    GC_SETVS(0x004u | ((ntc > 4u ? 4u : ntc) << 8));
}

int gquad_draw(const float *xy, float z, u32 ntc, const float *tc)
{
    static const u8 cx[4] = { 0, 2, 2, 0 }, cy[4] = { 1, 1, 3, 3 };
    u32 v, t;
    if (ntc > 4u) return 0;
    GQ_BEGIN(GQ_TRIANGLEFAN);
    for (v = 0; v < 4u; v++) {
        for (t = 0; t < ntc; t++) GQ_V2F(GQ_TEXCOORD0 + (s32)t, tc[4u * t + cx[v]], tc[4u * t + cy[v]]);
        GQ_V4F(-1, xy[cx[v]], xy[cy[v]], z, 1.0f);
    }
    GQ_END();
    return 1;
}
#pragma GCC pop_options
#endif
