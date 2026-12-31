/* shotfs.c - stage A: screenshots (D:\screenshots) and playtest bug snapshots (D:\bugs) that survive a full drive,
 * a folder at the FATX entry limit, name collisions, counter wraps and a failure mid-write.
 * docs/modules/filesystem.md stage A; owner decisions O1-O5 (section 6).
 *
 * #included by occ.c in every flavour (release ships it). Runs only when a screenshot / snapshot is requested (game thread,
 * PASSIVE, synchronous): zero cost per frame. Kernel calls by ordinal from the PE export table (as telem.c / seam.c do).
 *
 * #50: zero-WC-CPU-read 512-byte aligned BMP FATX DMA screenshots:
 *  - Standard top-down 32 bpp BMP header padded to 512 B (bfOffBits = 512, biHeight = -H, bytes 54..511 = 0).
 *  - Opened with FILE_NO_INTERMEDIATE_BUFFERING | FILE_SYNCHRONOUS_IO_NONALERT (0x68): sector 0 from a 512 B aligned
 *    stack buffer, sectors 1..N DMA'd straight from page-aligned NV2A linear temp pixel_va (0 CPU reads of WC memory),
 *    then FileEndOfFileInformation (20) sets exact EOF = 512 + img_bytes (trims tail bytes for non-512B-aligned sizes).
 *  - Retires static 64 KB SHOT_BUF_SIZE stage buffer and EXALLOC_OCC(6 * SS_BM) (reuses fx_dbuf + 2512 B ss_bm0).
 *
 * One scan per boot and folder, lazily at the first request: NtQueryDirectoryFile over the folder fills number bitmaps
 * (shotNNNN.bmp / occNNNN.bin / shotNNNN.tmp; or NNNN folders) and the entry count. From then on the folder state
 * is tracked in RAM (create / delete / rename update it): no more probing with FILE_CREATE, no O(N^2) walk. FILE_CREATE stays
 * the authority (a foreign file with a free-looking name is a collision: the number is marked used and the next one tried).
 * Numbers form a window on the circle 0..9999: next = the number after the newest = the start of the largest free gap, oldest =
 * the first used number after that gap. The counter wraps instead of stopping at 9999.
 * Limits (all bounded): shot_max / bug_max items (ini, defaults 250 / 100), a hard cap of SS_ENT_CAP entries per folder (under
 * the FATX knee at 768), a free-space floor of SS_FLOOR bytes on the volume. Over a limit the oldest item (shot + its occ dump;
 * a bug folder with its three files) is deleted. A shot is written as shotNNNN.tmp and renamed to
 * .bmp only when every write succeeded: no short .bmp can exist; a failed write deletes the .tmp. */

#ifdef H7_SHOT_HOSTTEST
#include <stdint.h>
#endif

#define SHOT_BMP_HDR_BYTES 512u
#define SHOT_FATX_SECTOR   512u

typedef struct {
    uint32_t img_bytes;   /* exact W * H * 4 */
    uint32_t dma_bytes;   /* 512-byte padded DMA length from pixel_va */
    uint32_t eof_bytes;   /* exact file size: 512 + img_bytes */
    uint8_t  need_trim;   /* 1 if dma_bytes > img_bytes (set EOF after DMA) */
} shot_dma_plan_t;

static inline void shot_put_u16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static inline void shot_put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

/* Builds 512 B aligned top-down 32bpp BMP header & validates zero-WC DMA plan.
 * Branchless outside the header-zero loop (0 __udivdi3, 0 SSE2, 100% --cov-branch-elf).
 * Returns 0 on success, -1 on invalid dimensions, misaligned hdr512/pixel_va, or short alloc. */
static inline int shot_bmp512_prepare(uint8_t *hdr512, uintptr_t pixel_va,
                                      uint32_t w, uint32_t h,
                                      uint32_t alloc_bytes,
                                      shot_dma_plan_t *plan)
{
    uint8_t dummy_hdr[SHOT_BMP_HDR_BYTES];
    shot_dma_plan_t dummy_plan;
    uintptr_t hp = (uintptr_t)hdr512;
    uintptr_t pp = (uintptr_t)plan;
    uint32_t dims_ok = (uint32_t)(w != 0u) & (uint32_t)(h != 0u)
                     & (uint32_t)(w <= 4096u) & (uint32_t)(h <= 4096u);
    uint32_t ptrs_ok = (uint32_t)(hp != 0u) & (uint32_t)(pp != 0u)
                     & (uint32_t)((hp & (SHOT_FATX_SECTOR - 1u)) == 0u)
                     & (uint32_t)(pixel_va != 0u)
                     & (uint32_t)((pixel_va & (SHOT_FATX_SECTOR - 1u)) == 0u);
    uint32_t safe_w  = w & (0u - dims_ok);
    uint32_t safe_h  = h & (0u - dims_ok);
    uint32_t img     = (safe_w * safe_h) << 2; /* 32bpp, max 64 MiB -> fits u32 */
    uint32_t dma     = (img + (SHOT_FATX_SECTOR - 1u)) & ~(SHOT_FATX_SECTOR - 1u);
    uint32_t ok      = dims_ok & ptrs_ok & (uint32_t)(dma <= alloc_bytes);
    uintptr_t m      = (uintptr_t)0 - (uintptr_t)ok;
    uint8_t *dst     = (uint8_t *)((hp & m) | ((uintptr_t)dummy_hdr & ~m));
    shot_dma_plan_t *out = (shot_dma_plan_t *)((pp & m) | ((uintptr_t)&dummy_plan & ~m));
    uint32_t i;

    for (i = 0u; i < SHOT_BMP_HDR_BYTES; ++i) dst[i] = 0u;
    dst[0] = 'B';
    dst[1] = 'M';
    shot_put_u32(dst + 2u,  SHOT_BMP_HDR_BYTES + img);      /* bfSize */
    shot_put_u32(dst + 10u, SHOT_BMP_HDR_BYTES);            /* bfOffBits = 512 */
    shot_put_u32(dst + 14u, 40u);                           /* biSize */
    shot_put_u32(dst + 18u, safe_w);                        /* biWidth */
    shot_put_u32(dst + 22u, (uint32_t)(-(int32_t)safe_h));  /* biHeight = -H (top-down) */
    shot_put_u16(dst + 26u, 1u);                            /* biPlanes */
    shot_put_u16(dst + 28u, 32u);                           /* biBitCount */
    shot_put_u32(dst + 34u, img);                           /* biSizeImage */

    out->img_bytes = img;
    out->dma_bytes = dma;
    out->eof_bytes = SHOT_BMP_HDR_BYTES + img;
    out->need_trim = (uint8_t)(dma != img);
    return (int)ok - 1;
}

#ifndef H7_SHOT_HOSTTEST
#pragma GCC push_options
#pragma GCC optimize("Os")                 /* cold code (one use per screenshot): size over speed */
#define SS_ENT_CAP    700u                 /* entries per folder (all names): under the 768 knee of FATX directory storage */
#define SS_FLOOR      0x04000000u          /* 64 MiB kept free on the volume (Halo's saves live on the same partition; O3) */
#define SS_BM         1256u                /* bytes of one 10000-bit number bitmap (u32 aligned) */
#define SS_DEL_COUNT  4u                   /* deletions per request for the soft count limit */
#define SS_DEL_MAX    32u                  /* deletions per request in all (entry cap / free space) */
#define SS_DRIVE      "\\??\\D:\\"
u32 ss_shot_max = 250;                     /* ini shot_max (asm ini_extra_load) */
u32 ss_bug_max = 100;                      /* ini bug_max (playtest) */
u32 ss_err;                                /* reason of the last refusal: 0 none, 1 disk full, 2 limit, 3 create / rename failed, 4 write failed */
u32 ss_del;                                /* items deleted since boot (shots + bug snapshots) */
u32 ss_ndel;                               /* ... by the last request */
u32 ss_next0;                              /* screenshot store: the next number (asm copies it to g_shot_next) */
u32 ss_cur;                                /* the number the request in progress works on */
u32 ss_shot_eof;                           /* exact BMP file size written by ss_shot_write_bmp (0 on failure) */
u32 ss_nent0, ss_nent1;                    /* entries in D:\screenshots / D:\bugs as tracked (tests, xbx peek) */
u32 ss_scans;                              /* directory scans since boot (tests: once per folder) */
#ifdef TELEM
u32 ss_prune_keep = 0xFFFFFFFFu;           /* telem mailbox (set by xbx): keep this many shots, 0xFFFFFFFF = idle */
u32 ss_prune_done;                         /* ... completed prunes */
#endif

struct ss_store {
    u8 *a, *b, *c;                         /* a: shot / snapshot-folder numbers, b: occ numbers (bug store: foreign names), c: .tmp numbers (shots) */
    u32 nent, nitems, next, scanned;
    const char *dir;
};
#if defined(PLAYTEST) || defined(TELEM)
#define SS_BUGDIR     "\\??\\D:\\bugs"     /* dev / playtest only (D-arch-64): a release build writes only D:\screenshots and D:\halo_hd.ini */
#else
#define SS_BUGDIR     ""                   /* (release: ss_bug_new is never called) */
#endif
static u8 ss_bm0[2512];                    /* shot + occ bitmaps (2 * SS_BM = 2512 B < 4 KiB; zero heap alloc) */
static struct ss_store ss_st[2] = { { ss_bm0, ss_bm0 + SS_BM, 0, 0, 0, 0, 0, "\\??\\D:\\screenshots" }, { 0, 0, 0, 0, 0, 0, 0, SS_BUGDIR } };
static u8 *ss_pool;                        /* initialized sentinel (ss_bm0 in release, dv_pool_alloc bug bitmaps in dev/playtest) */
static char ss_p[96];                      /* the path being used */
static u16 ss_sk[8]; static u32 ss_nsk;    /* numbers that could not be deleted during this request */

/* the kernel calls themselves are the shared layer's (fsx.c, busy flag, corruption note, one implementation) */
/* Keep the implicit ss_p argument: str_cat's extra destination argument grows release . */
static u32 ss_cat(u32 k, const char *s) { while (*s) ss_p[k++] = *s++; ss_p[k] = 0; return k; }
static u32 ss_dec4(u32 k, u32 n)
{
    ss_p[k] = (char)('0' + n / 1000u % 10u); ss_p[k + 1] = (char)('0' + n / 100u % 10u);
    ss_p[k + 2] = (char)('0' + n / 10u % 10u); ss_p[k + 3] = (char)('0' + n % 10u); ss_p[k + 4] = 0;
    return k + 4u;
}
static __attribute__((noinline)) u32 ss_fmt(const char *dir, const char *pfx, u32 n, const char *ext)
{
    return ss_cat(ss_dec4(ss_cat(ss_cat(0, dir), pfx), n), ext);
}
/* ss_p (length n) opened with the given access / disposition / options */
static s32 ss_open(u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr) { return fx_open(ss_p, n, h, access, disp, opts, attr); }
static void ss_close(void *h) { fx_close(h); }
void ss_unlink(void *h) { fx_unlink(h); }           /* delete on close (needs DELETE access) */
/* ss_p: delete it. 0 = gone (deleted or never there), 1 = could not be deleted (open elsewhere, folder not empty) */
static u32 ss_rm(u32 n, u32 isdir) { return fx_rm(ss_p, n, isdir); }

/* ---- the bitmaps ---- */
static u32 ss_bit(const u8 *m, u32 n) { return (m[n >> 3] >> (n & 7u)) & 1u; }
static void ss_set(u8 *m, u32 n, u32 v) { if (v) m[n >> 3] |= (u8)(1u << (n & 7u)); else m[n >> 3] &= (u8)~(1u << (n & 7u)); }
static u32 ss_used(u32 k, u32 n) { const struct ss_store *s = &ss_st[k]; return ss_bit(s->a, n) | (k ? ss_bit(s->b, n) : 0u); }
static void ss_pool_get(void)
{
    if (ss_pool) return;
#if defined(PLAYTEST) || defined(TELEM)
    {
        u8 *p = (u8 *)dv_pool_alloc(2u * SS_BM);
        u32 i, lim = (2u * SS_BM) & (0u - (u32)(p != 0));
        for (i = 0; i < lim; i++) p[i] = 0;
        ss_st[1].a = p;
        ss_st[1].b = (u8 *)((uintptr_t)p + (SS_BM & (0u - (u32)(p != 0))));
        ss_pool = p;
    }
#else
    ss_pool = ss_bm0;
#endif
}
void ss_boot(void) { ss_pool_get(); }       /* playtest: allocated at boot, not at the first snapshot */

/* used numbers of store k on the circle: the count, the first number of the largest free gap (= the next number) and the first
 * used number after it (= the oldest) */
static u32 ss_gap(u32 k, u32 *next, u32 *oldest)
{
    u32 n, i, u0 = 10000u, cnt = 0, run = 0, rs = 0, best = 0, bs = 0;
    for (n = 0; n < 10000u; n++) if (ss_used(k, n)) { if (u0 == 10000u) u0 = n; cnt++; }
    *next = 0; *oldest = 0;
    if (!cnt) return 0;
    for (i = 0; i < 10000u; i++) {
        n = u0 + i; if (n >= 10000u) n -= 10000u;
        if (ss_used(k, n)) { if (run > best) { best = run; bs = rs; } run = 0; }
        else { if (!run) rs = n; run++; }
    }
    if (run > best) { best = run; bs = rs; }
    *next = bs; n = bs + best; if (n >= 10000u) n -= 10000u; *oldest = n;
    return cnt;
}
static u32 ss_num(const char *s, u32 n)     /* n decimal digits -> value, or 10000 if one is not a digit */
{
    u32 i, v = 0;
    for (i = 0; i < n; i++) { if (s[i] < '0' || s[i] > '9') return 10000u; v = v * 10u + (u32)(s[i] - '0'); }
    return v;
}
static u32 ss_pfx(const char *s, u32 nl, const char *p, u32 pl)   /* the name starts with p (case-insensitive: the names are letters, digits, . _) */
{
    u32 i;
    if (nl < pl) return 0;
    for (i = 0; i < pl; i++) { u8 c = (u8)s[i]; if (c >= 'A' && c <= 'Z') c |= 0x20u; if (c != (u8)p[i]) return 0; }
    return 1;
}
static void ss_account(u32 k) { if (k) ss_nent1 = ss_st[1].nent; else ss_nent0 = ss_st[0].nent; }

/* the scan (see the header); buf / blen: the asm side's staging buffer. Returns 1 when the store is usable. */
static u32 ss_scan(u32 k, u8 *buf, u32 blen)
{
    struct ss_store *s = &ss_st[k]; void *h; u32 first = 1, n, i, nx, ol, got, ndel = 0; s32 r;
    u8 tmp_bm[SS_BM];
    u32 use_fx = (u32)(buf == 0);
    uintptr_t bm = (uintptr_t)0 - (uintptr_t)use_fx;
    buf  = (u8 *)(((uintptr_t)fx_dbuf & bm) | ((uintptr_t)buf & ~bm));
    blen = ((u32)sizeof(fx_dbuf) & (0u - use_fx)) | (blen & ~(0u - use_fx));
    if (s->scanned) return 1;
    ss_pool_get();
    if (!ss_pool || !buf || blen < 512u) return 0;
    s->c = tmp_bm;
    for (i = 0; i < SS_BM; i++) s->a[i] = s->b[i] = s->c[i] = 0;
    s->nent = 0; s->nitems = 0;
    n = ss_cat(0, s->dir);
    r = ss_open(n, &h, 0x00100001u, 3 /* FILE_OPEN_IF: created when missing */, 0x21, 0x10);
    if (r < 0) return 0;
    ss_scans++;
    while (s->nent <= 4100u) {
        u8 *e = buf;
        got = fx_qdir(h, buf, blen, first);
        first = 0;
        if (!got) break;
        for (;;) {
            u32 nl = *(u32 *)(e + 60); const char *nm = (const char *)(e + 64);
            if (!(nl == 1u && nm[0] == '.') && !(nl == 2u && nm[0] == '.' && nm[1] == '.')) {
                s->nent++;
                if (k == 0) {
                    if (nl == 12u && ss_pfx(nm, nl, "shot", 4) && (n = ss_num(nm + 4, 4)) < 10000u) {
                        if (nm[8] == '.' && ((u8)nm[9] | 0x20u) == 'b' && ((u8)nm[10] | 0x20u) == 'm' && ((u8)nm[11] | 0x20u) == 'p') ss_set(s->a, n, 1);
                        else if (nm[8] == '.' && ((u8)nm[9] | 0x20u) == 't' && ((u8)nm[10] | 0x20u) == 'm' && ((u8)nm[11] | 0x20u) == 'p') ss_set(s->c, n, 1);
                    } else if (nl == 11u && ss_pfx(nm, nl, "occ", 3) && (n = ss_num(nm + 3, 4)) < 10000u && nm[7] == '.'
                               && ((u8)nm[8] | 0x20u) == 'b' && ((u8)nm[9] | 0x20u) == 'i' && ((u8)nm[10] | 0x20u) == 'n') ss_set(s->b, n, 1);
                } else {
                    if (nl == 4u && (n = ss_num(nm, 4)) < 10000u) ss_set(s->a, n, 1);
                }
            }
            if (!*(u32 *)e || s->nent > 4100u) break;
            e += *(u32 *)e;
        }
    }
    ss_close(h);
    if (k == 0) {                                          /* leftovers: a .tmp of a cut write, an occ dump without its shot */
        for (n = 0; n < 10000u; n++) {
            if (ss_bit(s->c, n)) {                         /* (At most SS_DEL_MAX deletions in a scan; the remaining entries are harmless) */
                if (ndel < SS_DEL_MAX) {
                    i = ss_fmt(s->dir, "\\shot", n, ".tmp");
                    if (!ss_rm(i, 0) && s->nent) s->nent--;
                    ndel++;
                }
                ss_set(s->c, n, 0);
            }
            if (ss_bit(s->b, n) && !ss_bit(s->a, n)) {
                if (ndel < SS_DEL_MAX) {
                    i = ss_fmt(s->dir, "\\occ", n, ".bin");
                    if (!ss_rm(i, 0) && s->nent) s->nent--;
                    ndel++;
                }
                ss_set(s->b, n, 0);
            }
        }
    }
    ss_gap(k, &nx, &ol);
    for (n = 0, i = 0; n < 10000u; n++) if (ss_bit(s->a, n)) i++;
    s->nitems = i; s->next = nx; s->scanned = 1; s->c = 0;
    if (k == 0) ss_next0 = nx;
    ss_account(k);
    return 1;
}

/* free bytes on the volume of store k >= need + floor? A failing query counts as yes (the checked writes decide). */
static u32 ss_space_ok(u32 k, u32 need, u32 floor)
{
    void *h; unsigned long long av; u32 n;
    n = ss_cat(0, ss_st[k].dir);
    if (ss_open(n, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 1;
    n = fx_avail(h, &av);
    ss_close(h);
    return !n || av >= (unsigned long long)need + floor;
}

/* delete item n of store k (a shot with its occ dump, or a snapshot folder with its files). 1 = gone */
static u32 ss_del_item(u32 k, u32 n)
{
    struct ss_store *s = &ss_st[k]; u32 i, b;
    if (k == 0) {
        i = ss_fmt(s->dir, "\\shot", n, ".bmp");
        if (ss_rm(i, 0)) return 0;
        ss_set(s->a, n, 0); if (s->nent) s->nent--;
        if (s->nitems) s->nitems--;
        i = ss_fmt(s->dir, "\\occ", n, ".bin");
        b = ss_bit(s->b, n);
        if (!ss_rm(i, 0) && b && s->nent) s->nent--;
        ss_set(s->b, n, 0);
    } else {
        static const char *const fl[3] = { "\\screen.bmp", "\\core.bin", "\\state.txt" };
        u32 d, j;
        d = ss_fmt(s->dir, "\\", n, "");     /* \??\D:\bugs\NNNN: its three files, then the folder */
        for (j = 0; j < 3u; j++) ss_rm(ss_cat(d, fl[j]), 0);
        if (ss_rm(d, 1)) return 0;
        ss_set(s->a, n, 0); if (s->nent) s->nent--;
        if (s->nitems) s->nitems--;
    }
    ss_del++; ss_ndel++; ss_account(k);
    return 1;
}
/* delete the oldest deletable item at or after *pos on the circle; 1 = deleted */
static u32 ss_del_oldest(u32 k, u32 *pos)
{
    struct ss_store *s = &ss_st[k]; u32 t, n = *pos, j;
    for (t = 0; t < 10000u; t++, n = n + 1u >= 10000u ? 0u : n + 1u) {
        if (!ss_bit(s->a, n)) continue;
        for (j = 0; j < ss_nsk && ss_sk[j] != n; j++) ;
        if (j < ss_nsk) continue;
        if (ss_del_item(k, n)) { *pos = n; return 1; }
        if (ss_nsk >= 8u) return 0;
        ss_sk[ss_nsk++] = (u16)n;                           /* refused (open elsewhere): the next oldest */
    }
    return 0;
}
/* make room for one more item: 0 = ok, 1 = no free space, 2 = at the limit. need = bytes the item will use. */
static u32 ss_room(u32 k, u32 need)
{
    struct ss_store *s = &ss_st[k]; u32 nx, ol, ndel = 0, hard, soft, items = k ? ss_bug_max : ss_shot_max, ents = k ? 1u : 2u;
    ss_nsk = 0; ss_gap(k, &nx, &ol);
    for (;;) {
        hard = 0;
        if (s->nent + ents > SS_ENT_CAP) hard = 2;
        else if (need && !ss_space_ok(k, need, SS_FLOOR)) hard = 1;
        soft = s->nitems >= items && ndel < SS_DEL_COUNT;
        if (!hard && !soft) return 0;
        if (ndel >= SS_DEL_MAX || !ss_del_oldest(k, &ol)) return hard;
        ndel++;
    }
}
/* the next free number of store k (bits checked, FILE_CREATE is the authority); 10000 = none */
static u32 ss_pick(u32 k)
{
    struct ss_store *s = &ss_st[k]; u32 n = s->next, t;
    if (n >= 10000u) n = 0;
    for (t = 0; t < 10000u && (ss_bit(s->a, n) || (k && ss_bit(s->b, n))); t++) n = n + 1u >= 10000u ? 0u : n + 1u;
    return t < 10000u ? n : 10000u;
}
static void ss_fail(u32 k, u32 why) { ss_err = why; ss_account(k); }

/* screenshots ------------------------------------------------------------------------------------------------------------- */
/* a handle on D:\screenshots\shotNNNN.tmp (write + delete access) for a shot of 'need' bytes (+ its occ dump), or 0 with ss_err */
void *ss_shot_begin(u8 *buf, u32 need)
{
    struct ss_store *s = &ss_st[0]; u32 r, n, i, t; void *h; s32 st;
    ss_err = 0; ss_ndel = 0;
    if (!ss_scan(0, buf, 0x10000u)) { ss_fail(0, 3); return 0; }
    r = ss_room(0, need);
    if (r) { ss_fail(0, r); return 0; }
    for (t = 0; t < 16u; t++) {
        n = ss_pick(0);
        if (n >= 10000u) { ss_fail(0, 2); return 0; }
        i = ss_fmt(s->dir, "\\shot", n, ".tmp");
        st = ss_open(i, &h, 0x40110000u, 2 /* FILE_CREATE */, 0x68u /* non-cached FATX DMA */, 0x80);
        if (st >= 0) { ss_cur = n; s->nent++; ss_account(0); return h; }
        if (st == (s32)0xC0000035) { ss_set(s->a, n, 1); s->nitems++; s->nent++; continue; }       /* a foreign file of that name: used */
        if (st == (s32)0xC000003A || st == (s32)0xC0000034) s->scanned = 0;                        /* the folder is gone: rescan (creates it) */
        ss_fail(0, 3); return 0;
    }
    ss_fail(0, 3); return 0;
}
/* #50: Write 512 B aligned BMP header (sector 0) + direct non-cached FATX DMA of pixel_va (sectors 1..N,
 * zero CPU reads of WC memory), then set exact EOF = 512 + img_bytes via FileEndOfFileInformation (20).
 * Branchless so --cov-branch-elf hits 100% of blocks on every capture. Returns 1 on success, 0 on failure. */
u32 ss_shot_write_bmp(void *h, u32 pixel_va, u32 w, u32 h_px, u32 alloc_bytes)
{
    u8 hdr_raw[SHOT_BMP_HDR_BYTES + SHOT_FATX_SECTOR];
    u8 *hdr512 = (u8 *)(((uintptr_t)hdr_raw + (SHOT_FATX_SECTOR - 1u)) & ~(uintptr_t)(SHOT_FATX_SECTOR - 1u));
    shot_dma_plan_t plan;
    u32 ok = (u32)(shot_bmp512_prepare(hdr512, (uintptr_t)pixel_va, w, h_px, alloc_bytes, &plan) == 0);
    u32 eof[2];
    ok &= fx_io(h, 1u, hdr512, SHOT_BMP_HDR_BYTES & (0u - ok), 0);
    ok &= fx_io(h, 1u, (void *)(uintptr_t)pixel_va, plan.dma_bytes & (0u - ok), 0);
    eof[0] = plan.eof_bytes & (0u - ok);
    eof[1] = 0u;
    ok &= (u32)(fx_setinfo(h, eof, 8u, 20u) >= 0); /* FileEndOfFileInformation = 20 */
    ss_shot_eof = plan.eof_bytes & (0u - ok);
    return ok;
}

/* rename the .tmp of the number ss_cur to .bmp (fail = 0) or delete it; closes h. Returns ss_cur + 1 on success, 0 on failure. */
u32 ss_shot_end(void *h, u32 fail)
{
    struct ss_store *s = &ss_st[0]; u32 n = ss_cur, i; s32 r = -1;
    if (!fail) {
        i = ss_fmt(s->dir, "\\shot", n, ".bmp");
        r = fx_rename(h, ss_p, i, 0);                       /* FileRenameInformation (as telem.c tl_rename) */
        if (r < 0) { ss_err = 3; if (r == (s32)0xC0000035) { ss_set(s->a, n, 1); s->nitems++; s->nent++; } }   /* a foreign shotNNNN.bmp appeared: that number is used */
    } else ss_err = 4;
    if (r < 0) { ss_unlink(h); ss_close(h); if (s->nent) s->nent--; ss_account(0); return 0; }
    ss_close(h);
    ss_set(s->a, n, 1); s->nitems++; s->next = n + 1u >= 10000u ? 0u : n + 1u; ss_next0 = s->next; ss_account(0);
    return n + 1u;
}
/* the occ dump of the shot just written was created (ok) or deleted again by the asm side (not ok) */
void ss_occ_note(u32 ok)
{
    struct ss_store *s = &ss_st[0];
    if (ok && ss_cur < 10000u) { ss_set(s->b, ss_cur, 1); s->nent++; ss_account(0); }
}

/* playtest bug snapshots -------------------------------------------------------------------------------------------------- */
/* a new bug folder D:\bugs\NNNN: the number, or 0xFFFFFFFF with ss_err. It first makes room (limit, free space for 'need' bytes:
 * the oldest snapshots are deleted). */
u32 ss_bug_new(u8 *buf, u32 blen, u32 need)
{
    struct ss_store *s = &ss_st[1]; u32 r, n, i, t; void *h; s32 st;
    ss_err = 0; ss_ndel = 0;
    if (!ss_scan(1, buf, blen)) { ss_fail(1, 3); return 0xFFFFFFFFu; }
    r = ss_room(1, need); if (r) { ss_fail(1, r); return 0xFFFFFFFFu; }
    for (t = 0; t < 16u; t++) {
        n = ss_pick(1);
        if (n >= 10000u) { ss_fail(1, 2); return 0xFFFFFFFFu; }
        i = ss_fmt(s->dir, "\\", n, "");
        st = ss_open(i, &h, 0x00100001u, 2 /* FILE_CREATE */, 0x21, 0x10);
        if (st >= 0) {
            ss_close(h); ss_cur = n;
            ss_set(s->a, n, 1); s->nitems++;
            s->nent++; s->next = n + 1u >= 10000u ? 0u : n + 1u; ss_account(1);
            return n;
        }
        if (st == (s32)0xC0000035) { ss_set(s->b, n, 1); s->nent++; continue; }      /* occupied by something else: used (never deleted: bit in b, not a) */
        if (st == (s32)0xC000003A || st == (s32)0xC0000034) s->scanned = 0;
        ss_fail(1, 3); return 0xFFFFFFFFu;
    }
    ss_fail(1, 3); return 0xFFFFFFFFu;
}

#ifdef TELEM
/* shots prune: poke ss_prune_keep = N (xbx poke); the console deletes the oldest shots down to N, a few per Present */
void ss_poll(void)
{
    struct ss_store *s = &ss_st[0]; u32 nx, ol, i;
    if (ss_prune_keep == 0xFFFFFFFFu) return;
    if (!ss_scan(0, 0, 0)) { ss_prune_keep = 0xFFFFFFFFu; ss_prune_done++; return; }
    ss_nsk = 0; ss_gap(0, &nx, &ol);
    for (i = 0; i < 8u && s->nitems > ss_prune_keep; i++) if (!ss_del_oldest(0, &ol)) break;
    if (s->nitems <= ss_prune_keep || ss_nsk) { ss_prune_keep = 0xFFFFFFFFu; ss_prune_done++; }
}
#endif
#pragma GCC pop_options
#endif /* !H7_SHOT_HOSTTEST */
