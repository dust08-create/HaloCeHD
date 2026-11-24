/* gpu_surf.c - (2): own surfaces and surface / texture views for mod GPU passes (#included by occ.c after
 * gpu_ctx.c, release and telem builds; in normal play seam.c  builds a scene view; governor / AA1 T2 surfaces later).
 *
 * Memory:
 *  - gsurf_perm_alloc(bytes, protect): PERMANENT contiguous memory for governor targets / readback buffers, straight from
 *    MmAllocateContiguousMemoryEx (import 0x1D6728), highest 0x07FFAFFF (below 128 MB, the fb pool's / hybrid temp's
 *    limit), page aligned; never from fb_pool_alloc, so mode switches never touch it; never freed. Untiled and without
 *    Z compression by construction: nothing here assigns a tile region (tile_set), and compression is a tile-region
 *    property. protect 0x404 (WC) for render targets, 4 (cached) for CPU readback (governor r1 §4.2). A result that is not
 *    wholly below 0x07FFB000 is freed again and 0 returned.
 *  - gsurf_mode_alloc(bytes): PER-MODE memory for AA1 (E / scratch: depend on the resolution mode) from the frame-buffer
 *    pool (fb_pool_alloc, which falls back to the kernel when the pool is full; fb_pool_free takes both), WC, 16 KB
 *    aligned as the hybrid temp. Valid until the next mode switch with a D3D reset: res_switch frees every one of them
 *    (gsurf_mode_free_all via gsurf_mode_switch_free, 51_fb_pool.asm) after the GPU-idle wait and before FreeFB, so
 *    the pool's bump allocator resets with D3D's own frame buffers. A switch without a reset (same frame buffers, e.g.
 *    720P <-> 480P WIDE) keeps them, as it keeps the hybrid temp. gsurf_mode_gen counts the frees: callers re-allocate
 *    when it changed. At most GS_NMODE (8) live at once (gsurf_mode_alloc returns 0 beyond); gsurf_mode_free(va) gives
 *    one back early (only safe once GPU reads have finished). The fb pool's entry points are stored into gsurf_fbp_alloc / _free by fb_pool_init (boot).
 *
 * Headers (Xbox D3D resource header, 0x18 bytes; Halo's own screen alias 0x7E7D4 builds them the same way):
 *    +0 Common = type (0x00050000 surface / 0x00040000 texture) | external refcount 0x100 (the gocc / hybrid convention:
 *       D3D's AddRef / Release / SetTexture internal counts never bring it to 0, so D3D never destroys our header),
 *    +4 Data = physical address (VA & 0x0FFFFFFF), +8 Lock 0, +0xC Format = 0x00010029 | code << 8 (DMA A, colour
 *       border, 2D, 1 level: Halo's 0x11229 for LIN_A8R8G8B8), +0x10 Size = (pitch / 64 - 1) << 24 | (H - 1) << 12 |
 *       (W - 1) (linear formats only), +0x14 Parent 0.
 *  gsurf_hdr: a header over memory; gsurf_view: a linear view of an existing linear surface's data with an explicit
 *  format / size / pitch (e.g. LIN_A8R8G8B8 1280x720 pitch 0x2800 over the MSAA back buffer, or W x H pitch 0x1400 over
 *  the hybrid temp; RE §2g Q1 / Q3), refused if it would reach past the source's own pitch x height; gsurf_depth16: a
 *  LIN_D16 depth surface header (pitch = 2W rounded up to 64). All return 1 when built, 0 (header zeroed) when the
 *  arguments are invalid: unknown format, W / H outside 1..4096, pitch not a multiple of 64, below W x bpp or above
 *  0x4000 (the 8-bit Size field). */
struct gsurf { u32 common, data, lock, format, size, parent; };   /* D3DSurface / D3DTexture header (pass its address) */

#define GS_SURFACE        0x00050000u
#define GS_TEXTURE        0x00040000u
#define GS_REF            0x100u
#define GS_LIN_R5G6B5     0x11u
#define GS_LIN_A8R8G8B8   0x12u
#define GS_LIN_X8R8G8B8   0x1Eu
#define GS_LIN_D24S8      0x2Eu
#define GS_LIN_D16        0x30u
#define GS_FMT(code)      (0x00010029u | ((code) << 8))
#define GS_HIGHEST        0x07FFAFFFu                                   /* as fb_pool_init / hybrid_alloc */
#ifdef FLIGHTREC
#define GS_KALLOC fr_contig_alloc
#define GS_KFREE fr_contig_free
#else
#define GS_KALLOC         (*(u32 (GC_STD **)(u32, u32, u32, u32, u32))0x1D6728)   /* MmAllocateContiguousMemoryEx */
#define GS_KFREE          (*(void (GC_STD **)(u32))0x1D66DC)            /* MmFreeContiguousMemory */
#endif
#define GS_NMODE          8u

u32 gsurf_fbp_alloc, gsurf_fbp_free;      /* asm fb_pool_alloc / fb_pool_free (stdcall), set by fb_pool_init */
u32 gsurf_perm_bytes, gsurf_perm_fail;    /* permanent bytes allocated / allocations refused */
u32 gsurf_mode_va[GS_NMODE];              /* live per-mode allocations (0 = free entry) */
#ifdef FLIGHTREC
u32 fr_gs_mode_used, fr_gs_mode_peak, fr_gs_mode_count, fr_gs_mode_size[GS_NMODE];
#endif
u32 gsurf_mode_gen;                       /* + 1 per gsurf_mode_free_all that freed something */

static u32 gs_bpp(u32 code)
{
    switch (code) {
    case GS_LIN_A8R8G8B8: case GS_LIN_X8R8G8B8: case GS_LIN_D24S8: return 4;
    case GS_LIN_R5G6B5: case GS_LIN_D16: return 2;
    }
    return 0;
}

u32 gsurf_perm_alloc(u32 bytes, u32 protect)
{
    u32 va;
    bytes = (bytes + 0xFFFu) & ~0xFFFu;
    if (!bytes) return 0;
    va = GS_KALLOC(bytes, 0, GS_HIGHEST, 0x1000, protect);
    if (!va) { gsurf_perm_fail++; return 0; }
    if ((va & 0x0FFFFFFFu) + bytes > GS_HIGHEST + 1u) { GS_KFREE(va); gsurf_perm_fail++; return 0; }
    gsurf_perm_bytes += bytes;
    return va;
}

u32 gsurf_mode_alloc(u32 bytes)
{
    u32 i, va;
    if (!gsurf_fbp_alloc || !bytes) return 0;
    for (i = 0; i < GS_NMODE && gsurf_mode_va[i]; i++) ;
    if (i == GS_NMODE) return 0;
    va = ((u32 (GC_STD *)(u32, u32, u32, u32, u32))gsurf_fbp_alloc)((bytes + 0x3FFFu) & ~0x3FFFu, 0, GS_HIGHEST, 0x4000, 0x404);
#ifdef FLIGHTREC
    if (va) { fr_gs_mode_size[i] = (bytes+0x3FFFu)&~0x3FFFu; fr_gs_mode_used+=fr_gs_mode_size[i]; fr_gs_mode_count++;
        if (fr_gs_mode_used>fr_gs_mode_peak) fr_gs_mode_peak=fr_gs_mode_used; }
#endif
    gsurf_mode_va[i] = va;
    return va;
}

void gsurf_mode_free(u32 va)
{
    u32 i;
    for (i = 0; i < GS_NMODE; i++)
        if (va && gsurf_mode_va[i] == va) { ((void (GC_STD *)(u32))gsurf_fbp_free)(va); gsurf_mode_va[i] = 0;
#ifdef FLIGHTREC
            fr_gs_mode_used -= fr_gs_mode_size[i]; fr_gs_mode_size[i]=0; fr_gs_mode_count--;
#endif
 return; }
}

/* res_switch (reset path, GPU idle, before FreeFB): every per-mode allocation back to the pool */
void gsurf_mode_free_all(void)
{
    u32 i, n = 0;
    for (i = 0; i < GS_NMODE; i++)
        if (gsurf_mode_va[i]) { ((void (GC_STD *)(u32))gsurf_fbp_free)(gsurf_mode_va[i]); gsurf_mode_va[i] = 0;
#ifdef FLIGHTREC
            fr_gs_mode_used -= fr_gs_mode_size[i]; fr_gs_mode_size[i]=0; fr_gs_mode_count--;
#endif
 n++; }
    if (n) gsurf_mode_gen++;
}

int gsurf_hdr(struct gsurf *s, u32 type, u32 code, u32 va, u32 w, u32 h, u32 pitch)
{
    u32 bpp = gs_bpp(code);
    memset(s, 0, sizeof *s);
    if (!bpp || w - 1u >= 4096u || h - 1u >= 4096u || (pitch & 63u) || pitch < w * bpp || pitch > 0x4000u) return 0;
    s->common = type | GS_REF;
    s->data = va & 0x0FFFFFFFu;
    s->format = GS_FMT(code);
    s->size = ((pitch / 64u - 1u) << 24) | ((h - 1u) << 12) | (w - 1u);
    return 1;
}

int gsurf_view(struct gsurf *v, const struct gsurf *src, u32 type, u32 code, u32 w, u32 h, u32 pitch)
{
    u32 sp = ((src->size >> 24) + 1u) * 64u, sh = ((src->size >> 12) & 0xFFFu) + 1u;
    if (!src->size || (u32)h * pitch > sp * sh) { memset(v, 0, sizeof *v); return 0; }   /* swizzled source / too big */
    return gsurf_hdr(v, type, code, src->data, w, h, pitch);
}

int gsurf_depth16(struct gsurf *s, u32 va, u32 w, u32 h)
{
    return gsurf_hdr(s, GS_SURFACE, GS_LIN_D16, va, w, h, (w * 2u + 63u) & ~63u);
}
