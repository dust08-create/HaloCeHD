/* gpu_pass.c - (6): the EMPTY PASS (debug builds only: #included by occ.c under TELEM, after gocc.c), the
 * shared hardware gate of AA1 stage S and governor M1's lock test. All of the 007 plumbing on one frame path, with no
 * visible effect: at gm_post (40_gpu_timing.asm, end of the 3D of every 3D window, before sun glow / HUD), when the
 * PC poke gpass_on != 0:
 *     gpu_ctx_save -> gspan_begin(GSPAN_G12(0)) -> SetRenderTarget(own 256x144 R5G6B5 + LIN_D16, permanent, gpu_surf.c)
 *     -> Clear(target + Z: colour gpass_color, z 1.0) -> gspan_end(GSPAN_G12(0)) -> gpu_ctx_restore
 * The pass draws nothing into Halo's targets and writes no stencil (its own depth surface has none; the Clear flags do
 * not include D3DCLEAR_STENCIL). Its only mod pushes are the two span GET_REPORTs (gpu_push.c); everything else goes
 * through Halo's D3D setters. No KickOff of its own (D3D's MakeSpace / Present kick).
 * After every Present (31_present_pacing.asm) gspan_frame(g_gcal) runs while the poke is on: GPU time of the pass in
 * gspan_us[0] (two frames later; gspan_valid bit 0, gspan_miss), passes run in gpass_n, failed target allocations in
 * gpass_nomem (the pass is then skipped).
 * Targets: dv_contig_alloc(2 x 72 KB, WC) on the first pass that runs, never freed (survives mode switches and map
 * loads by design, governor r1 §4.2); gpass_va = their VA (0 = not allocated yet).
 * Release builds: none of this exists (the poke is telem-only;  "Empty pass"). */
#define GP_W              256u
#define GP_H              144u
#define GP_BYTES          (GP_W * GP_H * 2u)
#define GP_SETRT          ((void (GC_STD *)(u32, u32))0x1812C0)
#define GP_CLEAR          ((void (GC_STD *)(u32, u32, u32, u32, float, u32))0x1830A0)
#define GP_CLEAR_TARGET   0xF0u                  /* Xbox D3DCLEAR_TARGET (R | G | B | A) */
#define GP_CLEAR_ZBUFFER  0x01u                  /* (D3DCLEAR_STENCIL 0x02 deliberately not used) */

u32 gpass_on;                             /* PC poke: 0 off (default), 1 = run the empty pass at every gm_post */
u32 gpass_color = 0xFF00FF00u;            /* clear colour of the own target (never visible) */
u32 gpass_va, gpass_n, gpass_nomem;
static struct gsurf gp_col, gp_z;
static struct gpu_ctx gp_ctx;

void gpass_run(void)
{ DEV_SCOPE();
    FR_SCOPE(gpass_run);
    if (!gpass_on) return;
    if (!gpass_va) {
        gpass_va = dv_contig_alloc(2u * GP_BYTES, 0, GS_HIGHEST, 0x1000, 0x404);                /* dev memory (dv_mem); 2 x 72 KB, whole pages */
        if (gpass_va && (gpass_va & 0x0FFFFFFFu) + 2u * GP_BYTES > GS_HIGHEST + 1u) { dv_contig_free(gpass_va, 2u * GP_BYTES); gpass_va = 0; }
        if (!gpass_va) { gpass_nomem++; return; }
        gsurf_hdr(&gp_col, GS_SURFACE, GS_LIN_R5G6B5, gpass_va, GP_W, GP_H, GP_W * 2u);
        gsurf_depth16(&gp_z, gpass_va + GP_BYTES, GP_W, GP_H);
    }
    gown_begin(GOR_PASS);                                         /* one gpu_own.c region (attribution / CHECK) */
    gpu_ctx_save(&gp_ctx);
    gspan_begin(GSPAN_G12(0));
    GP_SETRT((u32)&gp_col, (u32)&gp_z);
    GP_CLEAR(0, 0, GP_CLEAR_TARGET | GP_CLEAR_ZBUFFER, gpass_color, 1.0f, 0);
    gspan_end(GSPAN_G12(0));
    gpu_ctx_restore(&gp_ctx);
    gown_end(GOR_PASS, GO_RS | GO_REPORT | GO_KEEPRT);             /* (surface / viewport / states put back by gpu_ctx_restore) */
    gpass_n++;
}

