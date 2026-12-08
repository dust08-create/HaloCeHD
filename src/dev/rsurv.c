/* rsurv.c - #611 (#609 D1, P1): the RAM survival map. TELEM builds only (telem / study / ptagent); the release has none of it (0 B). docs/modules/dump.md.
 * Question: which 4 KB physical pages keep their contents across (1) a quick reboot into another xbe (telem_kexec), (2) the warm SMC reset (smc_reset_polled),
 * (3) a 0xCF9 reset. Pokes (tools/measure/rsurv_job.py): rs_seq, optional rs_xbe (a D: name for path 1; empty = this xbe), then rs_req = 1 | 2 | 3.
 *  Before the reset (rs_go, from disk_sim.c dk_tick at Present 600 or later: a boot-time reservation broke video, telem.c):
 *   marker blocks (64 KB each, a known pattern that depends on the physical address) are reserved at fixed physical windows, every 4 KB page of RAM is hashed
 *   (hash 0 = an all-zero page) into D:\rsurv_tab.bin (512 B header + one u32 per page), then the chosen path runs. Nothing else is touched: no hook, no patch.
 *  On the next boot (rs_early, fsx.c fx_ini_load right after hg_ini; fallback rs_tick at the first Present): every page is hashed again and compared with the table;
 *   D:\rsurv_res.bin = 512 B header (counters, image extents, marker verdicts) + 2 bits per page (0 changed to non-zero, 1 same non-zero, 2 changed to zero, 3 same zero).
 *   The table is invalidated (magic cleared) so a later boot never compares again. Read the globals with hw.py peek rs_s (struct rs_stat).
 * RAM is read through the kernel's identity map (0x80000000 + physical, MmIsAddressValid per 4 MB chunk). No kernel structure is touched; an error aborts BEFORE the reset. */
#ifdef TELEM
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
#define RS_TMAGIC 0x31565352u               /* 'RSV1': the table */
#define RS_RMAGIC 0x31525352u               /* 'RSR1': the result */
#define RS_MAXPG  32768u                    /* 128 MB (the dev kit); more RAM is clamped */
#define RS_HDR    512u
#define RS_NM     7u                        /* marker windows (rs_win) */
#define RS_MKPG   16u                       /* pages per marker block */
#define RS_VA     0x80000000u
#define RS_UNMAP  0xFFFFFFFEu               /* the hash of a page whose 4 MB chunk is not mapped */
struct rs_stat { u32 state, err, path, seq, npages, cnt[4], unmap, when, nmark, cyc_lo, cyc_hi, mk_alloc; };
/* state: 0 idle; 1 pre-reset running; 2 table saved, reset issued; 0x10 compare done; 0x11 no table; 0x12 bad table; 0x13 read / write error (err = NTSTATUS);
 * 0x20 bad request; 0x21 no RAM size; 0x22 file error before the reset (err = NTSTATUS, nothing was reset); 0x23 no launch page for path 1 */
struct rs_stat rs_s;
u32 rs_req, rs_seq;                          /* the pokes */
u32 rs_w_mb = 64, rs_w_kb = 16384;           /* path 4: the window left NON-persisted (physical base in MB, size in KB); the rest of RAM is persisted before the quick reboot */
char rs_xbe[24];                             /* path 1 only: the D: xbe to launch (empty: this one) */
static u32 rs_booted;
#define RS_CH 256u                          /* pages per chunk (1 MB): the buffers below are cave bytes in the TELEM image */
static u32 rs_buf[RS_CH], rs_now[RS_CH], rs_bmc[RS_CH / 16u], rs_hdr[128], rs_rhdr[128];
static u32 rs_mkphys[RS_NM], rs_mkn[RS_NM];
static unsigned long long rs_cyc;
static const u32 rs_off0[2] = { 0, 0 };
static const u32 rs_win[RS_NM][2] = {        /* [lo, hi) physical windows: low RAM, ~32 MB, 64 MB (retail top), the dev kit's extra 64 MB, next to the KBC record page at 96 MB (below and above), the top */
    { 0x00100000u, 0x00800000u }, { 0x01F00000u, 0x02100000u }, { 0x03F00000u, 0x04100000u }, { 0x04100000u, 0x04400000u },
    { 0x05E00000u, 0x06000000u }, { 0x06001000u, 0x06100000u }, { 0, 0 } /* the top: filled at run time */ };

static u32 rs_pat(u32 pa) { return (pa * 0x9E3779B1u) ^ 0xC3A5F00Du; }
/* one page: 2 x 32-bit lanes (a = sum, b = sum of sums: position sensitive), 0 for an all-zero page, else bit 0 set. Scalar: the loop is bound by the memory read, MMX would not help (docs/modules/dump.md) */
static u32 rs_hash_page(const u32 *p)
{
    u32 a = 0, b = 0, o = 0, i;
    for (i = 0; i < 1024u; i += 4u) {
        u32 d0 = p[i], d1 = p[i + 1], d2 = p[i + 2], d3 = p[i + 3];
        a += d0; b += a; a += d1; b += a; a += d2; b += a; a += d3; b += a;
        o |= d0 | d1 | d2 | d3;
    }
    return o ? ((a ^ (b * 0x9E3779B1u)) | 1u) : 0u;
}
static unsigned long long rs_rdtsc(void) { u32 lo, hi; __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi)); return ((unsigned long long)hi << 32) | lo; }
static void rs_hash_chunk(u32 p0, u32 n, u32 *out)       /* n <= 1024 pages from page p0 (a 4 MB chunk) */
{
    u32 i; unsigned long long t0;
    if (!((k_valid_t)kx_export(174))((void *)(RS_VA + (p0 << 12)))) { for (i = 0; i < n; i++) out[i] = RS_UNMAP; return; }
    t0 = rs_rdtsc();
    for (i = 0; i < n; i++) out[i] = rs_hash_page((const u32 *)(RS_VA + ((p0 + i) << 12)));
    rs_cyc += rs_rdtsc() - t0;
}
static u32 rs_total_pages(u32 *avail)
{
    u32 mm[9], i;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = sizeof mm;
    if (((s32 (KS *)(u32 *))kx_export(181))(mm) < 0 || !mm[1]) return 0;      /* MmQueryStatistics: [1] total pages, [2] available */
    if (avail) *avail = mm[2];
    return mm[1] > RS_MAXPG ? RS_MAXPG : mm[1];
}
static void rs_img(u32 *base, u32 *size)                 /* this image's XBE header (mapped at its base 0x10000): base address and size of image */
{
    const u32 *x = (const u32 *)0x10000;
    *base = *size = 0;
    if (((k_valid_t)kx_export(174))((void *)0x10000) && x[0] == 0x48454258u) { *base = x[0x104 / 4]; *size = x[0x10C / 4]; }   /* 'XBEH' */
}
static void rs_fill_markers(u32 top)
{
    u32 i, k, pa, j; u32 *q;
    rs_s.nmark = rs_s.mk_alloc = 0;
    for (i = 0; i < RS_NM; i++) {
        u32 lo = rs_win[i][0], hi = rs_win[i][1], va;
        if (i == RS_NM - 1u) { hi = top; lo = top - 0x100000u; }
        if (hi > top || lo >= hi) continue;                                  /* not on this console */
        va = dv_contig_alloc(RS_MKPG * 0x1000u, lo, hi - 1u, 0x1000u, 4u);   /* cached RW */
        if (!va || va < RS_VA || va - RS_VA + RS_MKPG * 0x1000u > top) continue;
        pa = va - RS_VA;
        for (k = 0; k < RS_MKPG; k++) { q = (u32 *)(va + k * 0x1000u); for (j = 0; j < 1024u; j++) q[j] = rs_pat(pa + k * 0x1000u + j * 4u); }
        rs_mkphys[rs_s.nmark] = pa; rs_mkn[rs_s.nmark] = RS_MKPG; rs_s.nmark++; rs_s.mk_alloc++;
    }
}
static s32 rs_wr(void *h, const void *p, u32 n, const void *off)
{
    struct tl_iosb io;
    s32 r = ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, p, n, (void *)off);
    return r < 0 ? r : (io.info != n ? (s32)0xC000009Cu : 0);
}
static s32 rs_rd(void *h, void *p, u32 n)
{
    struct tl_iosb io;
    s32 r = ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, p, n, 0);
    return r < 0 ? r : (io.info != n ? (s32)0xC000009Cu : 0);
}
static void rs_fail(u32 st, s32 r, void *h) { rs_s.state = st; rs_s.err = (u32)r; if (h) ((k_close_t)kx_export(187))(h); }

/* ---- before the reset ---- */
static void rs_go(void)
{
    u32 path = rs_req, i, n, p0, top, avail = 0, ib, is; void *h = 0; s32 r;
    rs_req = 0;
    if (path < 1u || path > 4u) { rs_s.state = 0x20; return; }
    top = rs_total_pages(&avail);
    if (!top) { rs_s.state = 0x21; return; }
    rs_s.state = 1; rs_s.path = path; rs_s.seq = rs_seq; rs_s.npages = top; rs_s.err = 0; rs_cyc = 0;
    if ((path == 1u || path == 4u) && !rs_xbe[0]) { tl_self_prep(); if (!tl_self_ldp) { rs_s.state = 0x23; return; } }   /* the launch page exists before the hash: it is dev memory too */
    rs_fill_markers(top << 12);
    rs_img(&ib, &is);
    for (i = 0; i < 128u; i++) rs_hdr[i] = 0;
    rs_hdr[0] = RS_TMAGIC; rs_hdr[1] = 1; rs_hdr[2] = path; rs_hdr[3] = top; rs_hdr[4] = rs_seq; rs_hdr[5] = bg_tick(); rs_hdr[6] = rs_s.nmark;
    rs_hdr[8] = ib; rs_hdr[9] = is; rs_hdr[10] = avail; rs_hdr[11] = top; rs_hdr[14] = rs_w_mb; rs_hdr[15] = rs_w_kb;
    for (i = 0; i < rs_s.nmark; i++) { rs_hdr[16 + 2 * i] = rs_mkphys[i]; rs_hdr[17 + 2 * i] = rs_mkn[i]; }
    r = tl_fopen("rsurv_tab.bin", &h, 0x40100000u, 5 /* FILE_OVERWRITE_IF */);
    if (r < 0) { rs_fail(0x22, r, 0); return; }
    r = rs_wr(h, rs_hdr, RS_HDR, 0);
    for (p0 = 0; r >= 0 && p0 < top; p0 += RS_CH) {
        n = top - p0 < RS_CH ? top - p0 : RS_CH;
        rs_hash_chunk(p0, n, rs_buf);
        r = rs_wr(h, rs_buf, n * 4u, 0);
    }
    rs_hdr[12] = (u32)rs_cyc; rs_hdr[13] = (u32)(rs_cyc >> 32); rs_hdr[7] = 1;   /* stage 1: the table is complete */
    if (r >= 0) r = rs_wr(h, rs_hdr, RS_HDR, rs_off0);           /* the header again, with the hash time */
    if (r >= 0) { struct tl_iosb io; r = ((k_flush_t)kx_export(198))(h, &io); }
    if (r < 0) { rs_fail(0x22, r, h); return; }
    if (path == 4u) {                                            /* persist all of RAM except the window, 4 MB at a time; the stage word is flushed to the table BEFORE each call, so a refusal / hang leaves how far it got */
        u32 wl = rs_w_mb << 20, wh = wl + (rs_w_kb << 10), a, b, c;
        static const u32 off7[2] = { 28, 0 };
        for (c = 0; c < top && r >= 0; c += 1024u) {
            for (a = c << 12, b = (c + 1024u > top ? top : c + 1024u) << 12; a < b && r >= 0; ) {   /* [a, b) minus the window */
                u32 e = b;
                if (a >= wl && a < wh) { a = wh < b ? wh : b; continue; }
                if (a < wl && wl < e) e = wl;
                if (!((k_valid_t)kx_export(174))((void *)(RS_VA + a))) { a = e; continue; }
                rs_hdr[7] = 0x100u | (c >> 10); rs_s.state = 0x30; rs_s.err = a;                    /* about to persist [a, e) */
                r = rs_wr(h, &rs_hdr[7], 4, off7);
                if (r >= 0) { struct tl_iosb io; r = ((k_flush_t)kx_export(198))(h, &io); }
                if (r < 0) break;
                ((void (KS *)(void *, u32, u32))kx_export(178))((void *)(RS_VA + a), e - a, 1);      /* MmPersistContiguousMemory */
                a = e;
            }
        }
        if (r >= 0) { struct tl_iosb io; rs_hdr[7] = 0x200u; r = rs_wr(h, &rs_hdr[7], 4, off7); if (r >= 0) r = ((k_flush_t)kx_export(198))(h, &io); }
        if (r < 0) { rs_fail(0x22, r, h); return; }
    }
    ((k_close_t)kx_export(187))(h);
    rs_s.cyc_lo = (u32)rs_cyc; rs_s.cyc_hi = (u32)(rs_cyc >> 32); rs_s.state = 2;
    if (path == 1u || path == 4u) {                              /* the existing quick reboot: the asm main loop sees telem_launch_req (hg_planned, telem_kexec) */
        if (rs_xbe[0]) { rs_xbe[23] = 0; tl_launch_prep(rs_xbe); }
        else { *(u8 **)kx_export(164) = tl_self_ldp; telem_launch_req = 1; }
        return;
    }
    hg_planned();                                                /* an intended reset: no crash strike for the boot guard */
    if (path == 2u) { if (!hg_reset) { rs_s.state = 0x23; return; } __asm__ volatile("cli; wbinvd; jmp *%0" :: "r"(hg_reset) : "memory"); }
    else __asm__ volatile("cli; wbinvd; movw $0xCF9, %%dx; movb $0x0E, %%al; outb %%al, %%dx; 1: hlt; jmp 1b" ::: "eax", "edx", "memory");
}

/* ---- the next boot ---- */
static void rs_markers_check(void)
{
    u32 i, k, j, pa, cnt[3]; k_valid_t v = (k_valid_t)kx_export(174);
    for (i = 0; i < 16u; i++) { rs_rhdr[32 + 5 * i] = rs_rhdr[33 + 5 * i] = rs_rhdr[34 + 5 * i] = rs_rhdr[35 + 5 * i] = rs_rhdr[36 + 5 * i] = 0; }
    for (i = 0; i < rs_s.nmark && i < 16u; i++) {
        cnt[0] = cnt[1] = cnt[2] = 0;
        for (k = 0; k < rs_hdr[17 + 2 * i]; k++) {
            const u32 *q; u32 okc = 1, zc = 1;
            pa = rs_hdr[16 + 2 * i] + k * 0x1000u; q = (const u32 *)(RS_VA + pa);
            if (!v((void *)q)) { cnt[2]++; continue; }
            for (j = 0; j < 1024u; j++) { u32 d = q[j]; if (d != rs_pat(pa + j * 4u)) okc = 0; if (d) zc = 0; }
            cnt[okc ? 0 : zc ? 1 : 2]++;
        }
        rs_rhdr[32 + 5 * i] = rs_hdr[16 + 2 * i]; rs_rhdr[33 + 5 * i] = rs_hdr[17 + 2 * i];
        rs_rhdr[34 + 5 * i] = cnt[0]; rs_rhdr[35 + 5 * i] = cnt[1]; rs_rhdr[36 + 5 * i] = cnt[2];   /* pattern intact / all zero / other */
    }
}
static void rs_compare(u32 when)
{
    void *h = 0, *hr = 0; s32 r; u32 p0, n, i, ib, is, avail = 0;
    rs_s.when = when; rs_cyc = 0;
    r = tl_fopen("rsurv_tab.bin", &h, 0xC0100000u, 1 /* FILE_OPEN */);
    if (r < 0) { rs_s.state = 0x11; rs_s.err = (u32)r; return; }
    r = rs_rd(h, rs_hdr, RS_HDR);
    if (r < 0) { rs_fail(0x13, r, h); return; }
    if (rs_hdr[0] != RS_TMAGIC || rs_hdr[1] != 1u || !rs_hdr[3] || rs_hdr[3] > RS_MAXPG || rs_hdr[6] > 16u) { rs_fail(0x12, 0, h); return; }
    rs_s.npages = rs_hdr[3]; rs_s.path = rs_hdr[2]; rs_s.seq = rs_hdr[4]; rs_s.nmark = rs_hdr[6];
    for (i = 0; i < 4u; i++) rs_s.cnt[i] = 0;
    rs_s.unmap = 0;
    for (i = 0; i < 128u; i++) rs_rhdr[i] = 0;
    r = tl_fopen("rsurv_res.bin", &hr, 0x40100000u, 5 /* FILE_OVERWRITE_IF */);          /* the result: header (written last) + the 2-bit page map, streamed per chunk */
    if (r >= 0) r = rs_wr(hr, rs_rhdr, RS_HDR, 0);
    if (r < 0) { rs_fail(0x13, r, h); return; }
    for (p0 = 0; p0 < rs_s.npages; p0 += RS_CH) {
        n = rs_s.npages - p0 < RS_CH ? rs_s.npages - p0 : RS_CH;
        r = rs_rd(h, rs_buf, n * 4u);
        if (r < 0) break;
        rs_hash_chunk(p0, n, rs_now);
        for (i = 0; i < RS_CH / 16u; i++) rs_bmc[i] = 0;
        for (i = 0; i < n; i++) {
            u32 st;
            if (rs_now[i] == RS_UNMAP) { rs_s.unmap++; st = 0; }
            else st = (rs_now[i] == rs_buf[i] ? 1u : 0u) | (rs_now[i] ? 0u : 2u);
            rs_s.cnt[st]++;
            rs_bmc[i >> 4] |= st << ((i & 15u) * 2u);
        }
        r = rs_wr(hr, rs_bmc, ((n + 15u) >> 4) * 4u, 0);
        if (r < 0) break;
    }
    if (r < 0) { ((k_close_t)kx_export(187))(hr); rs_fail(0x13, r, h); return; }
    rs_img(&ib, &is);
    rs_rhdr[0] = RS_RMAGIC; rs_rhdr[1] = 1; rs_rhdr[2] = rs_hdr[2]; rs_rhdr[3] = rs_s.npages; rs_rhdr[4] = rs_hdr[4]; rs_rhdr[5] = rs_hdr[5]; rs_rhdr[6] = bg_tick(); rs_rhdr[7] = when;
    rs_rhdr[8] = rs_hdr[8]; rs_rhdr[9] = rs_hdr[9]; rs_rhdr[10] = ib; rs_rhdr[11] = is;      /* image before / after (base, size) */
    rs_total_pages(&avail); rs_rhdr[12] = rs_hdr[10]; rs_rhdr[13] = avail;                    /* available pages before / after */
    for (i = 0; i < 4u; i++) rs_rhdr[14 + i] = rs_s.cnt[i];
    rs_rhdr[24] = rs_hdr[14]; rs_rhdr[25] = rs_hdr[15]; rs_rhdr[26] = rs_hdr[7];               /* path 4: the window (MB, KB) and the last stage reached (1 table, 0x100|chunk persisting, 0x200 done) */
    rs_rhdr[18] = rs_s.unmap; rs_rhdr[19] = rs_s.nmark;
    rs_rhdr[20] = rs_hdr[12]; rs_rhdr[21] = rs_hdr[13]; rs_rhdr[22] = (u32)rs_cyc; rs_rhdr[23] = (u32)(rs_cyc >> 32);   /* hash cycles: the pre-reset pass, this pass */
    rs_markers_check();
    { static const u32 zero4 = 0; r = rs_wr(h, &zero4, 4, rs_off0); }   /* the table is spent: a later boot must not compare again */
    ((k_close_t)kx_export(187))(h);
    if (r >= 0) r = rs_wr(hr, rs_rhdr, RS_HDR, rs_off0);
    if (r >= 0) { struct tl_iosb io; r = ((k_flush_t)kx_export(198))(hr, &io); }
    ((k_close_t)kx_export(187))(hr);
    rs_s.state = r < 0 ? 0x13u : 0x10u; rs_s.err = (u32)(r < 0 ? r : 0);
}
static void rs_compare_b(u32 when)                              /* the file calls run with fx_busy raised (the crash filter then starts no file I/O of its own) */
{
#define RS_HAS(o) ((u32)kx_export(o) != 0x80010000u)             /* the export exists (an absent one has RVA 0) */
    if (!RS_HAS(190) || !RS_HAS(219) || !RS_HAS(236) || !RS_HAS(187) || !RS_HAS(198)) { rs_s.state = 0x11; return; }   /* (the emulators' kernels lack some) */
    fx_busy++; rs_compare(when); fx_busy--;
}
void rs_early(void)                                              /* fsx.c fx_ini_load, after hg_ini: the D: file layer is up, the game is not */
{
    if (rs_booted) return;
    rs_booted = 1;
    rs_compare_b(1);
}
void rs_tick(void)                                               /* disk_sim.c dk_tick, once per Present */
{
    if (!rs_booted) { rs_booted = 1; rs_compare_b(2); }          /* (no early call: the compare at the first Present) */
    if (rs_req && telem_presents >= 600u) { fx_busy++; rs_go(); fx_busy--; }
}
#pragma GCC pop_options
#endif
