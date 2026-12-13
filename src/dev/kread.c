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

static const u32 ks_k[64] = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u, 0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau, 0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u, 0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u, 0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u };
#define KS_ROR(x, n) (((x) >> (n)) | ((x) << (32u - (n))))

static void ks_block(u32 *h, const u8 *p)
{
    u32 w[64], a, b, c, d, e, f, g, hh, i, t1, t2;
    for (i = 0; i < 16u; i++) w[i] = (u32)p[4u * i] << 24 | (u32)p[4u * i + 1u] << 16 | (u32)p[4u * i + 2u] << 8 | p[4u * i + 3u];
    for (; i < 64u; i++) {
        u32 s0 = KS_ROR(w[i - 15u], 7) ^ KS_ROR(w[i - 15u], 18) ^ (w[i - 15u] >> 3), s1 = KS_ROR(w[i - 2u], 17) ^ KS_ROR(w[i - 2u], 19) ^ (w[i - 2u] >> 10);
        w[i] = w[i - 16u] + s0 + w[i - 7u] + s1;
    }
    a = h[0]; b = h[1]; c = h[2]; d = h[3]; e = h[4]; f = h[5]; g = h[6]; hh = h[7];
    for (i = 0; i < 64u; i++) {
        t1 = hh + (KS_ROR(e, 6) ^ KS_ROR(e, 11) ^ KS_ROR(e, 25)) + ((e & f) ^ (~e & g)) + ks_k[i] + w[i];
        t2 = (KS_ROR(a, 2) ^ KS_ROR(a, 13) ^ KS_ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
}
/* SHA-256 of n bytes at p into out[8] */
static void ks_hash(const u8 *p, u32 n, u32 *out)
{
    u32 h[8] = { 0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au, 0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u }, i, r = n & 63u;
    u8 t[128];
    for (i = 0; i + 64u <= n; i += 64u) ks_block(h, p + i);
    for (i = 0; i < r; i++) t[i] = p[n - r + i];
    t[r++] = 0x80;
    while ((r & 63u) != 56u) t[r++] = 0;
    { u32 bits_hi = n >> 29, bits_lo = n << 3; t[r++] = (u8)(bits_hi >> 24); t[r++] = (u8)(bits_hi >> 16); t[r++] = (u8)(bits_hi >> 8); t[r++] = (u8)bits_hi;
      t[r++] = (u8)(bits_lo >> 24); t[r++] = (u8)(bits_lo >> 16); t[r++] = (u8)(bits_lo >> 8); t[r++] = (u8)bits_lo; }
    ks_block(h, t);
    if (r > 64u) ks_block(h, t + 64);
    for (i = 0; i < 8u; i++) out[i] = h[i];
}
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
    static const u32 want[8] = { KS_H0, KS_H1, KS_H2, KS_H3, KS_H4, KS_H5, KS_H6, KS_H7 };
    const u8 *b; u32 i;
    if (!kx_has(447u)) { ks_id = 3; return; }
    b = (const u8 *)kx_export(447u);
    if (*(const u32 *)b != 0x494B584Fu || *(const u32 *)(b + 4) != 48u || *(const u32 *)(b + 8) != 1u) { ks_id = 5; return; }
    if (!(*(const u32 *)(b + 12) & 1u)) { ks_id = 4; return; }
    ks_idw = (u32)b[16] << 24 | (u32)b[17] << 16 | (u32)b[18] << 8 | b[19];
    for (i = 0; i < 32u && b[16u + i] == (u8)(want[i >> 2] >> (24u - 8u * (i & 3u))); i++) ;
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
    static const u32 want[8] = { KS_H0, KS_H1, KS_H2, KS_H3, KS_H4, KS_H5, KS_H6, KS_H7 };
    u32 got[8];
    sz = KS_SIZE;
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
            ks_hash(buf, sz, got);
            for (i = 0; i < 8u && got[i] == want[i]; i++) ;
            ks_state = i == 8u ? 1u : 7u;
        }
    }
    dv_contig_free((u32)buf, sz);
#else
    (void)img; (void)h; (void)buf; (void)at; (void)i; (void)raw; (void)rsz; (void)sz;
    ks_state = 8;
#endif
}
#pragma GCC pop_options
