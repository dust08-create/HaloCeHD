/* kread.c - #806 S1 (D-arch-296, D-arch-299): the kernel image carried as data, read back once at boot. TELEM (dev) builds only: #included by occ.c
 * after shotfs.c; the release and playtest flavours carry the same section H7KRNL but have none of this code (0 release bytes).
 *
 * The build (tools/h7 addKernel) appends the section H7KRNL after the cave: flags 0 (not preloaded, not writable, not executable), the pinned kernel file
 * (src/recipe/kernel.tsv: size KS_SIZE, SHA-256 KS_H0..KS_H7, both given to this file as -D by the build) in its raw data. The loader does not map a section
 * without the preload flag, so it costs no RAM at start. ks_boot (called once from fx_ini_load, after D: is usable) finds the section by name in the section
 * table of the image header (mapped at 0x10000), opens the running XBE read-only by XeImageFileName (326), reads the kernel bytes from the section's raw
 * offset into one dev block (dv_contig_alloc, the staging block of the later swap in miniature), hashes them (SHA-256) and compares size and hash with the
 * compiled-in pin. Nothing is written and nothing changes; there is no swap here. The block is freed at the end.
 * PC (xbx peek ks_state, the one result byte; S1's other readings were taken on hardware 12-13 and went, D-arch-304): 1 = match; 2 = no section H7KRNL in the image; 3 = the XBE did not open;
 * 4 = the read came back short; 5 = no memory for the block; 6 = the section is too small for KS_SIZE; 7 = read, but the SHA-256 differs from the pin; 8 = the build carries no pin.
 * SHA-256 is a serial chain of 32-bit rotates and adds, one 300 KB pass at boot, integer only (no MMX / SSE: boot, no FPU state to save). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define KS_HDR       0x10000u          /* the image header: where the loader maps it (the section table pointer is a VA inside it) */

u32 ks_state;

/* (#827: the SHA-256 is the loader's, loader/common/check.c, carried by src/dev/swap.c, which occ.c includes first: one copy for the check, the swap and probe1.) */
/* the section row named H7KRNL: 1 = found (*raw and *rsz set) */
static u32 ks_find(u32 *raw, u32 *rsz)
{
    const u8 *hd = (const u8 *)KS_HDR; u32 n = *(const u32 *)(hd + 0x11C), tab = *(const u32 *)(hd + 0x120), hs = *(const u32 *)(hd + 0x108), i, k;
    static const char nm[7] = "H7KRNL";
    if (n == 0 || n > 64u || hs < 0x200u || hs > 0x4000u || tab < KS_HDR || tab + 0x38u * n > KS_HDR + hs) return 0;
    for (i = 0; i < n; i++) {
        const u32 *s = (const u32 *)(tab + 0x38u * i); const char *c = (const char *)s[5];
        if ((u32)c < KS_HDR || (u32)c + 7u > KS_HDR + hs) continue;
        for (k = 0; k < 7u && c[k] == nm[k]; k++) ;
        if (k < 7u) continue;
        *raw = s[3]; *rsz = s[4];
        return 1;
    }
    return 0;
}
/* #817 (S2, D-arch-296): the kernel id. The fork's record version 5 carries the SHA-256 of the kernel file the loader copied; the kernel keeps it across quick restarts and
 * exports it as data, ordinal 447 oxos_kernel_id: 48 bytes = Magic 'OXKI', Size 48, Version 1, Flags (bit 0: the SHA is a loader's), Sha[32] (the digest's bytes in order).
 * The check reads that block (kx_has first: a stock, Cerbios or older OXOS table ends before 447) and compares the 32 bytes with the pin; it only reports, nothing acts on it.
 * PC (xbx peek ks_id, ks_idw): 1 = match; 2 = the kernel names a SHA and it differs from the pin; 3 = no export 447 (stock, Cerbios, a flashed older OXOS); 4 = 447 exists and
 * names no SHA (no hand-over, or an older loader); 5 = its block is not what this reads (magic, size or version); 8 = the build carries no pin. ks_idw = the first four bytes
 * of the kernel's SHA as a big-endian word (compare KS_H0), 0 when none. Run once (second call returns at once). */
u32 ks_id, ks_idw;
static void ks_idcheck(void)
{
    if (ks_id) return;
#ifdef KS_SIZE
    struct kexpect ex;
    const u8 *b; u32 i;
    swap_pin(&ex);
    if (!kx_has(447u)) { ks_id = 3; return; }
    b = (const u8 *)kx_export(447u);
    if (*(const u32 *)b != 0x494B584Fu || *(const u32 *)(b + 4) != 48u || *(const u32 *)(b + 8) != 1u) { ks_id = 5; return; }
    if (!(*(const u32 *)(b + 12) & 1u)) { ks_id = 4; return; }
    ks_idw = (u32)b[16] << 24 | (u32)b[17] << 16 | (u32)b[18] << 8 | b[19];
    for (i = 0; i < 32u && b[16u + i] == ex.sha[i]; i++) ;
    ks_id = i == 32u ? 1u : 2u;
#else
    ks_id = 8;
#endif
}
static void ks_boot(void)
{
    struct fx_astr *img; void *h = 0; u8 *buf; u32 at[2], i, raw = 0, rsz = 0, sz = 0;
    ks_idcheck();
    if (ks_state) return;
#ifdef KS_SIZE
    struct kexpect ex;
    u8 got[32];
    swap_pin(&ex);
    sz = ex.size;
    if (!ks_find(&raw, &rsz)) { ks_state = 2; return; }
    if (rsz < sz) { ks_state = 6; return; }
    img = (struct fx_astr *)kx_export(326);                        /* XeImageFileName: \Device\Harddisk0\Partition1\...\<this>.xbe */
    if (!img || !img->buf || !img->len) { ks_state = 3; return; }
    buf = (u8 *)dv_contig_alloc(sz, 0, GS_HIGHEST, 0x1000, 0x04);
    if (!buf) { ks_state = 5; return; }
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
    dv_contig_free((u32)buf, sz);
#else
    (void)img; (void)h; (void)buf; (void)at; (void)i; (void)raw; (void)rsz; (void)sz;
    ks_state = 8;
#endif
}
#pragma GCC pop_options
