/* kread.c - #806 S1 (D-arch-296, D-arch-299): the kernel image carried as data, read back once at boot. TELEM (dev) builds only: #included by occ.c
 * after shotfs.c; the release and playtest flavours carry the same section H7KRNL but have none of this code (0 release bytes).
 *
 * The build (tools/h7 addKernel) appends the section H7KRNL after the cave: flags 0 (not preloaded, not writable, not executable), the pinned kernel file
 * (src/recipe/kernel.tsv: size KS_SIZE, SHA-256 KS_H0..KS_H7, both given to this file as -D by the build) in its raw data. The loader does not map a section
 * without the preload flag, so it costs no RAM at start. ks_boot (called once by ks_first, the first statement of fx_ini_load: before the ini read, the saves import and ud_boot, #891) first asks which kernel runs (ks_front, src/dev/swap.c: #841 S4d, the swap
 * to our kernel unless the marker file D:\kswap.skip exists, D-arch-311..313, D-arch-318; our own pinned kernel: nothing at all, no file opened, ks_state 9). With the marker and a host kernel it finds the section by name in the section
 * table of the image header (mapped at 0x10000, ks_find in swap.c), opens the running XBE read-only by XeImageFileName (326), reads the kernel bytes from the section's raw
 * offset into one dev block (dv_contig_alloc, the staging block of the swap in miniature), hashes them (SHA-256) and compares size and hash with the
 * compiled-in pin. Nothing is written and nothing changes. The block is freed at the end.
 * PC (xbx peek ks_state, the one result byte; S1's other readings were taken on hardware 12-13 and went, D-arch-304): 1 = match; 2 = no section H7KRNL in the image; 3 = the XBE did not open;
 * 4 = the read came back short; 5 = no memory for the block; 6 = the section is too small for KS_SIZE; 7 = read, but the SHA-256 differs from the pin; 8 = the build carries no pin;
 * 9 = our kernel runs (ks_id 1): nothing done; (10 retired);11 = the swap refused (ks_why: the reason's number, swap.c KR_*).
 * SHA-256 is a serial chain of 32-bit rotates and adds, one 300 KB pass at boot, integer only (no MMX / SSE: boot, no FPU state to save). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

/* (#827: the SHA-256 is src/dev/swap_core.c's (MIT, #895), carried by src/dev/swap.c, which occ.c includes first: one copy for the check and the swap. #841: ks_state, ks_id, ks_idcheck and ks_find moved there too.)
 * The marker file is only tested, never written. */

static const char ks_skip_path[] = "\\??\\D:\\kswap.skip";
/* Any open error (not found, no media, anything) counts as no marker: the switch runs. Only a successful read-only open skips it. */
static u32 ks_marker(void)                                       /* 1 = the skip marker file exists beside the xbe or at D:\kswap.skip (D-arch-303, D-arch-318) */
{
    void *h;
#ifdef BOOT_SEC
    if (bs_skip()) return 1;
    if (sw_open(ks_skip_path, sizeof ks_skip_path - 1u, 1u, 0x60u, &h) < 0 || !h) return 0;
    sw_close(h);
    return 1;
#else
    if (fx_open(ks_skip_path, sizeof ks_skip_path - 1u, &h, 0x80100000u, 1, 0x60, 0x80) < 0) return 0;
    fx_close(h);
    return 1;
#endif
}
static void ks_boot(void)
{
    struct fx_astr *img; u8 *buf; u32 i, raw = 0, rsz = 0, sz = 0, mode, act;
#ifdef BOOT_SEC
    swap_bind();                                                   /* #976: bind kthunk from h7_kthunk[] FIRST (ks_idcheck, ks_marker, ksw_run all use it) */
#endif
    ks_idcheck();
    mode = ks_id != 1u && !ks_marker();                            /* our kernel: no file is opened at all */
    act = ks_front(mode);
    if (act == KA_NOOP) return;
    if (act == KA_GO) { swap_bind(); ksw_run(); }                  /* ksw_run does not return: the swap, or a refusal that ends at the dashboard */
    if (ks_state) return;
#ifdef KS_SIZE
    struct kexpect ex;
    u8 got[32];
    swap_pin(&ex);
    sz = ex.size;
    if (!ks_find(&raw, &rsz)) { ks_state = 2; return; }
    if (rsz < sz) { ks_state = 6; return; }
#ifdef BOOT_SEC
    img = (struct fx_astr *)kthunk[K_IMAGENAME];                   /* XeImageFileName (326) via XBE thunk table */
#else
    img = (struct fx_astr *)kx_export(326);                        /* XeImageFileName: \Device\Harddisk0\Partition1\...\<this>.xbe */
#endif
    if (!img || !img->buf || !img->len) { ks_state = 3; return; }
    buf = (u8 *)dv_contig_alloc(sz, 0, GS_HIGHEST, 0x1000, 0x04);
    if (!buf) { ks_state = 5; return; }
#ifdef BOOT_SEC
    {
        u32 nread = 0, rc = read_file_at(img->buf, img->len, raw, buf, sz, &nread);
        if (rc) ks_state = 3;
        else if (nread != sz) ks_state = 4;
        else {
            sha256(buf, sz, got);
            for (i = 0; i < 32u && got[i] == ex.sha[i]; i++) ;
            ks_state = i == 32u ? 1u : 7u;
        }
    }
#else
    {
        void *h = 0; u32 at[2];
        if (fx_open(img->buf, img->len, &h, 0x80100000u, 1, 0x60, 0x80) < 0) ks_state = 3;
        else {
            at[0] = raw; at[1] = 0;
            i = fx_io(h, 0, buf, sz, at);
            fx_close(h);
            if (!i) ks_state = 4;
            else {
                sha256(buf, sz, got);
                for (i = 0; i < 32u && got[i] == ex.sha[i]; i++) ;
                ks_state = i == 32u ? 1u : 7u;
            }
        }
    }
#endif
    dv_contig_free((u32)buf, sz);
#else
    (void)img; (void)buf; (void)i; (void)raw; (void)rsz; (void)sz;
    ks_state = 8;
#endif
}
#pragma GCC pop_options
#ifndef BOOT_SEC                                                    /* #900: in the boot section the entry is boot_sec.c's boot_main; ks_first is the cave's stub (src/dev/bootsec.c) */
void ks_first(void) { ks_boot(); }                                /* the first statement of fx_ini_load (fsx.c): before the ini read, SV_BOOT and ud_boot */
#endif
