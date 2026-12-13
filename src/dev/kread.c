/* kread.c - #806 S1 (D-arch-296, D-arch-299): the kernel image carried as data, read back once at boot. TELEM (dev) builds only: #included by occ.c
 * after shotfs.c; the release and playtest flavours carry the same section H7KRNL but have none of this code (0 release bytes).
 *
 * The build (tools/h7 addKernel) appends the section H7KRNL after the cave: flags 0 (not preloaded, not writable, not executable), the pinned kernel file
 * (src/recipe/kernel.tsv: size KS_SIZE, SHA-256 KS_H0..KS_H7, both given to this file as -D by the build) in its raw data. The loader does not map a section
 * without the preload flag, so it costs no RAM at start. ks_boot (called once from fx_ini_load, after D: is usable) finds the section by name in the section
 * table of the image header (mapped at 0x10000), opens the running XBE read-only by XeImageFileName (326), reads the kernel bytes from the section's raw
 * offset into one dev block (dv_contig_alloc, the staging block of the later swap in miniature), hashes them (SHA-256) and compares size and hash with the
 * compiled-in pin. Nothing is written and nothing changes; there is no swap here. The block is freed at the end.
 * PC (xbx peek): ks_state 1 = match; 2 = no section H7KRNL in the image; 3 = the XBE did not open; 4 = the read came back short; 5 = no memory for the block;
 * 6 = the section is too small for KS_SIZE; 7 = read, but size or SHA-256 differs from the pin; 8 = the build carries no pin. ks_sha[0..7] = the SHA-256 words (big
 * endian) of what was read, ks_want[0..7] the pin's; ks_ticks = KeQueryPerformanceCounter ticks for open + read + hash, ks_rticks the read alone, ks_freq the
 * ticks per second (3375000); ks_flags / ks_va / ks_raw / ks_rsz = the section's row; ks_nsec the sections in the table; ks_st the last file status;
 * ks_av0 / ks_av1 the kernel's free pages before the block and after it was freed (equal = the claim "no RAM", dv_avail_sample's MmQueryStatistics).
 * SHA-256 is a serial chain of 32-bit rotates and adds, one 300 KB pass at boot, integer only (no MMX / SSE: boot, no FPU state to save). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define KS_ORD_QPC   126u
#define KS_ORD_QPF   127u
#define KS_HDR       0x10000u          /* the image header: where the loader maps it (the section table pointer is a VA inside it) */

u32 ks_state, ks_ticks, ks_rticks, ks_freq, ks_flags, ks_va, ks_raw, ks_rsz, ks_nsec, ks_st, ks_av0, ks_av1, ks_size;
u32 ks_sha[8], ks_want[8];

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
static u32 ks_now(void)                                    /* KeQueryPerformanceCounter, low word (3.375 MHz: wraps in 21 minutes, intervals are short) */
{
    u32 lo, hi;
    __asm__ volatile("call *%2" : "=a"(lo), "=d"(hi) : "r"(kx_export(KS_ORD_QPC)) : "ecx", "memory", "cc");
    return lo;
}
static u32 ks_pages(void)                                  /* the kernel's available pages: MmQueryStatistics (ordinal 181), as dv_avail_sample (mm[1] total, mm[2] available) */
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = 36u;
    if (((s32 (__attribute__((stdcall)) *)(u32 *))kx_export(181u))(mm) < 0) return 0;
    return mm[2];
}
/* the section row named H7KRNL: 1 = found (ks_flags / ks_va / ks_raw / ks_rsz set) */
static u32 ks_find(void)
{
    const u8 *hd = (const u8 *)KS_HDR; u32 n = *(const u32 *)(hd + 0x11C), tab = *(const u32 *)(hd + 0x120), hs = *(const u32 *)(hd + 0x108), i, k;
    static const char nm[7] = "H7KRNL";
    ks_nsec = n;
    if (n == 0 || n > 64u || hs < 0x200u || hs > 0x4000u || tab < KS_HDR || tab + 0x38u * n > KS_HDR + hs) return 0;
    for (i = 0; i < n; i++) {
        const u32 *s = (const u32 *)(tab + 0x38u * i); const char *c = (const char *)s[5];
        if ((u32)c < KS_HDR || (u32)c + 7u > KS_HDR + hs) continue;
        for (k = 0; k < 7u && c[k] == nm[k]; k++) ;
        if (k < 7u) continue;
        ks_flags = s[0]; ks_va = s[1]; ks_raw = s[3]; ks_rsz = s[4];
        return 1;
    }
    return 0;
}
static void ks_boot(void)
{
    struct fx_astr *img; void *h = 0; u8 *buf; u32 t0, t1, t2, at[2], i, ok = 1;
    if (ks_state) return;
    ks_freq = (u32)((u32 (__attribute__((stdcall)) *)(void))kx_export(KS_ORD_QPF))();
#ifdef KS_SIZE
    ks_want[0] = KS_H0; ks_want[1] = KS_H1; ks_want[2] = KS_H2; ks_want[3] = KS_H3; ks_want[4] = KS_H4; ks_want[5] = KS_H5; ks_want[6] = KS_H6; ks_want[7] = KS_H7;
    ks_size = KS_SIZE;
    if (!ks_find()) { ks_state = 2; return; }
    if (ks_rsz < ks_size) { ks_state = 6; return; }
    img = (struct fx_astr *)kx_export(326);                        /* XeImageFileName: \Device\Harddisk0\Partition1\...\<this>.xbe */
    if (!img || !img->buf || !img->len) { ks_state = 3; return; }
    ks_av0 = ks_pages();
    buf = (u8 *)dv_contig_alloc(ks_size, 0, GS_HIGHEST, 0x1000, 0x04);
    if (!buf) { ks_state = 5; return; }
    t0 = ks_now();
    if (fx_open(img->buf, img->len, &h, 0x80100000u, 1, 0x60, 0x80) < 0) { ks_st = fx_last; ks_state = 3; dv_contig_free((u32)buf, ks_size); ks_av1 = ks_pages(); return; }
    at[0] = ks_raw; at[1] = 0;
    t1 = ks_now();
    ok = fx_io(h, 0, buf, ks_size, at);
    t2 = ks_now();
    ks_st = fx_last;
    fx_close(h);
    if (!ok) ks_state = 4;
    else {
        ks_hash(buf, ks_size, ks_sha);
        for (i = 0; i < 8u && ks_sha[i] == ks_want[i]; i++) ;
        ks_state = i == 8u ? 1u : 7u;
    }
    ks_rticks = t2 - t1; ks_ticks = ks_now() - t0;
    dv_contig_free((u32)buf, ks_size);
    ks_av1 = ks_pages();
#else
    (void)img; (void)h; (void)buf; (void)t0; (void)t1; (void)t2; (void)at; (void)i; (void)ok;
    ks_state = 8;
#endif
}
#pragma GCC pop_options
