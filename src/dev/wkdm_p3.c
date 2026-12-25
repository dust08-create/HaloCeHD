/* dev/wkdm_p3.c - #1295 S1: Pentium III MMX/SSE1 WKdm-P3 4 KB page codec + dev HW bench.
 *
 * Strictly dev-only (#ifdef TELEM) until S2 wires live zswap; 0 release bytes, 0 playtest bytes, 0 waivers.
 * Pure Pentium III ISA: MMX + SSE1 pmovmskb (ZERO SSE2).
 *
 * Format (4096 B = 1024 u32 words):
 *   [0..255]  : 2-bit tag stream (4 tags/byte): 00=zero, 01=exact dict, 10=high-22 partial, 11=literal
 *   [256..]   : packed payload: 01->1B idx, 10->2B (idx<<10)|(w&0x3FF), 11->4B LE literal
 *   Incompressible cutoff: aborts cleanly returning 0 if output > 3072 B (< 75%).
 */
#if defined(TELEM) || defined(H7_WKDM_HOSTTEST)

#include <stdint.h>

#define WKDM_WORDS     1024u
#define WKDM_TAG_BYTES  256u
#define WKDM_MAX_OUT   3072u

static inline uint32_t wkdm_hash(uint32_t w)
{
    return ((w >> 10) * 0x9E3779B1u) >> 28;
}

#ifndef H7_WKDM_HOSTTEST
#pragma GCC push_options
#pragma GCC optimize("O2")
static inline uint8_t wkdm_four_zero_mmx(const uint32_t *p)
{
    uint32_t m;
    __asm__ __volatile__(
        "pxor %%mm0, %%mm0\n\t"
        "movq (%1), %%mm1\n\t"
        "movq 8(%1), %%mm2\n\t"
        "pcmpeqd %%mm0, %%mm1\n\t"
        "pcmpeqd %%mm0, %%mm2\n\t"
        "packssdw %%mm2, %%mm1\n\t"
        "pmovmskb %%mm1, %0"
        : "=r"(m)
        : "r"(p)
        : "cc");
    return (m == 0xFFu) ? 1u : 0u;
}
#endif

uint32_t wkdm_compress_4k(const uint32_t *src, uint8_t *dst, uint32_t dst_cap)
{
    uint32_t dict[16];
    uint32_t i, lim, out;
    for (i = 0u; i < 16u; i++) dict[i] = 0u;
    lim = (dst_cap < WKDM_MAX_OUT) ? dst_cap : WKDM_MAX_OUT;
    if (lim <= WKDM_TAG_BYTES) return 0u;
    out = WKDM_TAG_BYTES;
    for (i = 0u; i < WKDM_WORDS; ) {
        uint8_t tb = 0u;
        uint32_t lane;
#ifndef H7_WKDM_HOSTTEST
        if (wkdm_four_zero_mmx(&src[i])) {
            dst[i >> 2] = 0u;
            i += 4u;
            continue;
        }
#endif
        for (lane = 0u; lane < 4u; lane++, i++) {
            uint32_t w = src[i];
            uint32_t h, d;
            if (w == 0u) continue;
            h = wkdm_hash(w);
            d = dict[h];
            if (d == w) {
                if (out + 1u > lim) goto fail;
                tb |= (uint8_t)(1u << (lane * 2u));
                dst[out++] = (uint8_t)h;
            } else if ((d >> 10) == (w >> 10)) {
                uint16_t v;
                if (out + 2u > lim) goto fail;
                tb |= (uint8_t)(2u << (lane * 2u));
                v = (uint16_t)((h << 10) | (w & 0x3FFu));
                dst[out++] = (uint8_t)v;
                dst[out++] = (uint8_t)(v >> 8);
                dict[h] = w;
            } else {
                if (out + 4u > lim) goto fail;
                tb |= (uint8_t)(3u << (lane * 2u));
                dst[out++] = (uint8_t)w;
                dst[out++] = (uint8_t)(w >> 8);
                dst[out++] = (uint8_t)(w >> 16);
                dst[out++] = (uint8_t)(w >> 24);
                dict[h] = w;
            }
        }
        dst[(i - 4u) >> 2] = tb;
    }
#ifndef H7_WKDM_HOSTTEST
    __asm__ __volatile__("emms");
#endif
    return out;
fail:
#ifndef H7_WKDM_HOSTTEST
    __asm__ __volatile__("emms");
#endif
    return 0u;
}

int wkdm_decompress_4k(const uint8_t *src, uint32_t src_len, uint32_t *dst)
{
    uint32_t dict[16];
    uint32_t i, in;
    if (src_len < WKDM_TAG_BYTES) return -1;
    for (i = 0u; i < 16u; i++) dict[i] = 0u;
    in = WKDM_TAG_BYTES;
    for (i = 0u; i < WKDM_WORDS; i++) {
        uint32_t tag = (src[i >> 2] >> ((i & 3u) * 2u)) & 3u;
        if (tag == 0u) {
            dst[i] = 0u;
        } else if (tag == 1u) {
            if (in + 1u > src_len) return -1;
            dst[i] = dict[src[in++] & 15u];
        } else if (tag == 2u) {
            uint16_t v;
            uint32_t h, w;
            if (in + 2u > src_len) return -1;
            v = (uint16_t)src[in] | ((uint16_t)src[in + 1u] << 8);
            in += 2u;
            h = (v >> 10) & 15u;
            w = (dict[h] & ~0x3FFu) | (v & 0x3FFu);
            dict[h] = w;
            dst[i] = w;
        } else {
            uint32_t w;
            if (in + 4u > src_len) return -1;
            w = (uint32_t)src[in]
              | ((uint32_t)src[in + 1u] << 8)
              | ((uint32_t)src[in + 2u] << 16)
              | ((uint32_t)src[in + 3u] << 24);
            in += 4u;
            dict[wkdm_hash(w)] = w;
            dst[i] = w;
        }
    }
    return (in == src_len) ? 0 : -1;
}

#ifndef H7_WKDM_HOSTTEST
/* Live Xbox 1.6 PIII HW benchmark (poke OCC_dev_wkdm_req = 1..4, peek OCC_g_wkdm_stat:32):
 *   1 = 256 pages (1 MiB) tag_data [0x2E2D18]
 *   2 = 256 pages (1 MiB) active BSP tail (0x81500000)
 *   3 = 128 pages (512 KB) sound_cache [0x2E2D20]
 *   4 = 256 pages (1 MiB) game_state [0x2E2D14]
 * g_wkdm_stat[0..7]:
 *   [0] pages_tested, [1] pages_comp, [2] total_comp_bytes, [3] comp_us_per_pg,
 *   [4] decomp_us_per_pg, [5] verify_errors, [6] ratio_pct_on_comp, [7] saved_kb
 */
volatile uint32_t dev_wkdm_req;
uint32_t g_wkdm_stat[8] __attribute__((aligned(4)));
static uint8_t  wkdm_cbuf[4096] __attribute__((aligned(16)));
static uint32_t wkdm_dbuf[1024] __attribute__((aligned(16)));

static inline uint32_t wkdm_rdtsc_lo(void)
{
    uint32_t lo, hi;
    __asm__ __volatile__("rdtsc" : "=a"(lo), "=d"(hi));
    return lo;
}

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

#ifndef H7_WKDM_HOSTTEST
#pragma GCC pop_options
#endif

#endif /* TELEM || H7_WKDM_HOSTTEST */
