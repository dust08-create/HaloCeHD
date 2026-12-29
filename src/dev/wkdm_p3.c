/* dev/wkdm_p3.c - #1295 S1/S2: Pentium III MMX/SSE1 WKdm-P3 v2 4 KB page codec + dev HW bench.
 *
 * Strictly dev-only (#ifdef TELEM) for standalone XBE bench (live kernel codec lives in
 * oxos/kernel/modules/mm_v2/oxos_mm_v2_zram.c); 0 release bytes, 0 playtest bytes, 0 waivers.
 * Pure Pentium III ISA: MMX + SSE1 (pmovmskb, prefetcht0) -- ZERO SSE2.
 *
 * Format v2 (4096 B = 1024 u32 words = 32 chunks of 32 words):
 *   [0..3]   : magic/version header: 'W','K','2',0 (4 B)
 *   [4..7]   : u32 zero_chunk_mask (bit c == 1 -> chunk c [32 words] is all zero, 0 tag/payload bytes)
 *   [8..]    : for each non-zero chunk c (bit c == 0):
 *                8 B tag stream (32 x 2-bit tags, 4 tags/byte) + variable payload bytes:
 *                  00 -> zero word (0 B)
 *                  01 -> exact dict match + RLE: byte = ((run-1) << 5) | (idx & 31), run in 1..8 (1 B)
 *                  10 -> high-22 partial match: u16 = (idx << 10) | (w & 0x3FF) (2 B)
 *                  11 -> literal u32 LE (4 B)
 * All-zero page compresses to 8 B. Incompressible cutoff: early bail at 1 KB (>960 B) or >3072 B total.
 */
#if defined(TELEM) || defined(H7_WKDM_HOSTTEST)

#include <stdint.h>

#define WKDM_WORDS        1024u
#define WKDM_CHUNKS       32u
#define WKDM_CHUNK_WORDS  32u
#define WKDM_HDR_BYTES    8u
#define WKDM_DICT_SIZE    32u
#define WKDM_MAX_OUT      3072u
#define WKDM_EARLY_OUT    960u

static inline uint32_t wkdm_hash(uint32_t w)
{
    return ((w >> 10) * 0x9E3779B1u) >> 27; /* 5-bit hash -> 0..31 */
}

#if !defined(H7_WKDM_HOSTTEST) && defined(__i386__)
#pragma GCC push_options
#pragma GCC optimize("O2")
/* Check 32 words (128 B = 4 PIII cache lines) for all-zero using MMX por + SSE1 pmovmskb/prefetcht0. */
static inline uint8_t wkdm_chunk_zero_mmx(const uint32_t *p)
{
    uint32_t m;
    __asm__ __volatile__(
        "prefetcht0 128(%1)\n\t"
        "movq   (%1),   %%mm0\n\t"
        "por    8(%1),  %%mm0\n\t"
        "por    16(%1), %%mm0\n\t"
        "por    24(%1), %%mm0\n\t"
        "por    32(%1), %%mm0\n\t"
        "por    40(%1), %%mm0\n\t"
        "por    48(%1), %%mm0\n\t"
        "por    56(%1), %%mm0\n\t"
        "por    64(%1), %%mm0\n\t"
        "por    72(%1), %%mm0\n\t"
        "por    80(%1), %%mm0\n\t"
        "por    88(%1), %%mm0\n\t"
        "por    96(%1), %%mm0\n\t"
        "por    104(%1),%%mm0\n\t"
        "por    112(%1),%%mm0\n\t"
        "por    120(%1),%%mm0\n\t"
        "pxor   %%mm1,  %%mm1\n\t"
        "pcmpeqd %%mm1, %%mm0\n\t"
        "pmovmskb %%mm0, %0"
        : "=r"(m)
        : "r"(p)
        : "cc");
    return (m == 0xFFu) ? 1u : 0u;
}

static inline void wkdm_emms(void) { __asm__ __volatile__("emms"); }
#else
static inline uint8_t wkdm_chunk_zero_mmx(const uint32_t *p)
{
    uint32_t i, acc = 0u;
    for (i = 0u; i < WKDM_CHUNK_WORDS; i++) acc |= p[i];
    return (acc == 0u) ? 1u : 0u;
}
static inline void wkdm_emms(void) {}
#endif

static inline void wkdm_put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline uint32_t wkdm_get_u32(const uint8_t *p)
{
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

uint32_t wkdm_compress_4k(const uint32_t *src, uint8_t *dst, uint32_t dst_cap)
{
    uint32_t dict[WKDM_DICT_SIZE];
    uint32_t c, lim, out, zmask = 0u;
    uint32_t i;

    lim = (dst_cap < WKDM_MAX_OUT) ? dst_cap : WKDM_MAX_OUT;
    if (lim < WKDM_HDR_BYTES) return 0u;

    for (i = 0u; i < WKDM_DICT_SIZE; i++) dict[i] = 0u;
    dst[0] = 'W'; dst[1] = 'K'; dst[2] = '2'; dst[3] = 0u;
    out = WKDM_HDR_BYTES;

    for (c = 0u; c < WKDM_CHUNKS; c++) {
        const uint32_t *cp = &src[c * WKDM_CHUNK_WORDS];
        uint32_t tag_pos, wi;

        if (c == 8u && out > WKDM_EARLY_OUT) goto fail; /* 1 KB early bailout */

        if (wkdm_chunk_zero_mmx(cp)) {
            zmask |= (1u << c);
            continue;
        }
        if (out + 8u > lim) goto fail;
        tag_pos = out;
        out += 8u;
        for (i = 0u; i < 8u; i++) dst[tag_pos + i] = 0u;

        for (wi = 0u; wi < WKDM_CHUNK_WORDS; ) {
            uint32_t w = cp[wi];
            uint32_t h, d;
            if (w == 0u) {
                wi++;
                continue;
            }
            h = wkdm_hash(w);
            d = dict[h];
            if (d == w) {
                uint32_t run = 1u;
                while (run < 8u && (wi + run) < WKDM_CHUNK_WORDS && cp[wi + run] == w)
                    run++;
                if (out + 1u > lim) goto fail;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(1u << ((wi & 3u) * 2u));
                dst[out++] = (uint8_t)(((run - 1u) << 5) | h);
                wi += run;
            } else if ((d >> 10) == (w >> 10)) {
                uint16_t v = (uint16_t)((h << 10) | (w & 0x3FFu));
                if (out + 2u > lim) goto fail;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(2u << ((wi & 3u) * 2u));
                dst[out++] = (uint8_t)v;
                dst[out++] = (uint8_t)(v >> 8);
                dict[h] = w;
                wi++;
            } else {
                if (out + 4u > lim) goto fail;
                dst[tag_pos + (wi >> 2)] |= (uint8_t)(3u << ((wi & 3u) * 2u));
                wkdm_put_u32(&dst[out], w);
                out += 4u;
                dict[h] = w;
                wi++;
            }
        }
    }

    wkdm_put_u32(&dst[4], zmask);
    wkdm_emms();
    return out;
fail:
    wkdm_emms();
    return 0u;
}

int wkdm_decompress_4k(const uint8_t *src, uint32_t src_len, uint32_t *dst)
{
    uint32_t dict[WKDM_DICT_SIZE];
    uint32_t c, i, in, zmask;

    if (src_len < WKDM_HDR_BYTES) return -1;
    if (src[0] != 'W' || src[1] != 'K' || src[2] != '2' || src[3] != 0u) return -1;

    zmask = wkdm_get_u32(&src[4]);
    for (i = 0u; i < WKDM_DICT_SIZE; i++) dict[i] = 0u;
    in = WKDM_HDR_BYTES;

    for (c = 0u; c < WKDM_CHUNKS; c++) {
        uint32_t *dp = &dst[c * WKDM_CHUNK_WORDS];
        uint32_t tag_pos, wi;

        if ((zmask >> c) & 1u) {
            for (wi = 0u; wi < WKDM_CHUNK_WORDS; wi++) dp[wi] = 0u;
            continue;
        }
        if (in + 8u > src_len) return -1;
        tag_pos = in;
        in += 8u;

        for (wi = 0u; wi < WKDM_CHUNK_WORDS; ) {
            uint32_t tag = (src[tag_pos + (wi >> 2)] >> ((wi & 3u) * 2u)) & 3u;
            if (tag == 0u) {
                dp[wi++] = 0u;
            } else if (tag == 1u) {
                uint8_t b;
                uint32_t h, run, w, r;
                if (in + 1u > src_len) return -1;
                b = src[in++];
                h = b & 31u;
                run = ((uint32_t)b >> 5) + 1u;
                if (wi + run > WKDM_CHUNK_WORDS) return -1;
                w = dict[h];
                for (r = 0u; r < run; r++) dp[wi + r] = w;
                wi += run;
            } else if (tag == 2u) {
                uint16_t v;
                uint32_t h, w;
                if (in + 2u > src_len) return -1;
                v = (uint16_t)src[in] | ((uint16_t)src[in + 1u] << 8);
                in += 2u;
                h = (v >> 10) & 31u;
                w = (dict[h] & ~0x3FFu) | (v & 0x3FFu);
                dict[h] = w;
                dp[wi++] = w;
            } else {
                uint32_t w;
                if (in + 4u > src_len) return -1;
                w = wkdm_get_u32(&src[in]);
                in += 4u;
                dict[wkdm_hash(w)] = w;
                dp[wi++] = w;
            }
        }
    }

    return (in == src_len) ? 0 : -1;
}

#ifndef H7_WKDM_HOSTTEST
volatile uint32_t dev_wkdm_req;
uint32_t g_wkdm_stat[8] __attribute__((aligned(4)));
static uint8_t  wkdm_cbuf[4096] __attribute__((aligned(16)));
static uint32_t wkdm_dbuf[1024] __attribute__((aligned(16)));

static inline uint32_t wkdm_rdtsc_lo(void) { return pf_now(); }

static void dev_wkdm_run(void)
{
    uint32_t mode = dev_wkdm_req;
    uint32_t base = 0u, npg = 256u, i, pcomp = 0u, tot_out = 0u, errs = 0u;
    uint32_t c_cyc = 0u, d_cyc = 0u;
    dev_wkdm_req = 0u;
    if (mode == 1u)      { base = *(volatile const uint32_t *)0x002E2D18u; npg = 256u; }
    else if (mode == 2u) { base = 0x81500000u; npg = 256u; }
    else if (mode == 3u) { base = *(volatile const uint32_t *)0x002E2D20u; npg = 128u; }
    else if (mode == 4u) { base = *(volatile const uint32_t *)0x002E2D14u; npg = 256u; }
    if (!base) return;
    for (i = 0u; i < npg; i++) {
        const uint32_t *pg = (const uint32_t *)(base + (i << 12));
        uint32_t t0 = wkdm_rdtsc_lo();
        uint32_t clen = wkdm_compress_4k(pg, wkdm_cbuf, 4096u);
        uint32_t t1 = wkdm_rdtsc_lo();
        c_cyc += (t1 - t0);
        if (clen) {
            uint32_t t2 = wkdm_rdtsc_lo();
            int rc = wkdm_decompress_4k(wkdm_cbuf, clen, wkdm_dbuf);
            uint32_t t3 = wkdm_rdtsc_lo();
            uint32_t k;
            d_cyc += (t3 - t2);
            pcomp++;
            tot_out += clen;
            if (rc != 0) {
                errs++;
            } else {
                for (k = 0u; k < WKDM_WORDS; k++) {
                    if (wkdm_dbuf[k] != pg[k]) { errs++; break; }
                }
            }
        }
    }
    g_wkdm_stat[0] = npg;
    g_wkdm_stat[1] = pcomp;
    g_wkdm_stat[2] = tot_out;
    g_wkdm_stat[3] = (c_cyc / npg) / 733u;
    g_wkdm_stat[4] = pcomp ? ((d_cyc / pcomp) / 733u) : 0u;
    g_wkdm_stat[5] = errs;
    g_wkdm_stat[6] = pcomp ? ((tot_out * 100u) / (pcomp * 4096u)) : 100u;
    g_wkdm_stat[7] = (pcomp * 4096u > tot_out) ? ((pcomp * 4096u - tot_out) >> 10) : 0u;
}
#endif

#if !defined(H7_WKDM_HOSTTEST) && defined(__i386__)
#pragma GCC pop_options
#endif

#endif /* TELEM || H7_WKDM_HOSTTEST */
