/*
 * Host unit tests for HaloCeHD Issue #147 (D-geaa-12):
 * 16-bit R5G6B5 corrected + dithered quarter render target (mirror & active camo).
 *
 * Includes src/gpu_surf.c and src/gpu_arena.c directly (no stubbing of gsurf_hdr).
 * Compile: gcc -O2 -Wall -Wextra -Werror -Isrc tests/cbmc/test_arena_q16.c -o test_arena_q16
 */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int8_t   s8;
typedef int16_t  s16;
typedef int32_t  s32;

/* Host-emulated Xbox D3D / kernel environment */
static u32 g_fake_rs[0x90];
static u32 g_setrs_calls;
static u32 g_last_rs_idx, g_last_rs_val;
static u32 g_alloc_va = 0x04000000u;
static u32 g_alloc_bytes;
static u32 g_free_calls;

static void host_setrs(u32 idx, u32 val)
{
    assert(idx < 0x90u);
    g_fake_rs[idx] = val;
    g_setrs_calls++;
    g_last_rs_idx = idx;
    g_last_rs_val = val;
}

static u32 host_kalloc(u32 n, u32 lo, u32 hi, u32 al, u32 pr)
{
    (void)lo; (void)hi; (void)al; (void)pr;
    g_alloc_bytes = n;
    return g_alloc_va;
}

static void host_kfree(u32 va)
{
    (void)va;
    g_free_calls++;
}

static void fb_pool_free(u32 va) { (void)va; }

/* Simulated Halo RT globals table (0x2E35AC .. 0x2E35F0) and stock RT headers */
static u32 g_halo_rt_mem[32];
static u32 g_stock_hdrs[16][6];

static u32 *host_ar_g(u32 addr)
{
    if (addr >= 0x2E35ACu && addr < 0x2E35ACu + sizeof(g_halo_rt_mem)) {
        return &g_halo_rt_mem[(addr - 0x2E35ACu) / 4u];
    }
    /* Map synthetic header addresses 0x00100000 + slot*0x20 + off */
    if (addr >= 0x00100000u && addr < 0x00100200u) {
        u32 idx = (addr - 0x00100000u) / 0x20u;
        u32 off = ((addr - 0x00100000u) % 0x20u) / 4u;
        return &g_stock_hdrs[idx][off];
    }
    assert(0 && "unexpected AR_G address in host test");
    return &g_halo_rt_mem[0];
}

static u32 host_release(u32 p) { (void)p; return 0; }
static u32 host_createtex(u32 w, u32 h, u32 lv, u32 u, u32 fmt, u32 pool, u32 outp)
{
    (void)w; (void)h; (void)lv; (void)u; (void)fmt; (void)pool; (void)outp;
    return 0;
}
static u32 host_getsurf(u32 t, u32 lv, u32 outp)
{
    (void)t; (void)lv; (void)outp;
    return 0;
}

#define GC_STD
#define GC_DEV            0u
#define GC_D(o)           0u
#define GC_RS             g_fake_rs
#define GC_RELEASE(p)     host_release(p)
#define GC_SETRS(i, v)    host_setrs((i), (v))
#define MEM_KALLOC        host_kalloc
#define MEM_KFREE         host_kfree

#include "gpu_surf.c"

/* Override hardware address macros for host execution before including gpu_arena.c */
#include "gpu_arena.c"

/* Helper to test ar_switch logic directly on host via gsurf_hdr + AR_QFMT */
static void test_quarter_header_and_modes(void)
{
    /* Default per-mode table must be 16-bit R5G6B5 across 480p / 720p / 1080i */
    assert(ar_qbpp[0] == 2u);
    assert(ar_qbpp[1] == 2u);
    assert(ar_qbpp[2] == 2u);

    /* Verify 16-bit R5G6B5 format word matches D3D linear DMA-B encoding */
    assert(AR_QFMT(GS_LIN_R5G6B5) == 0x0001112Au);
    assert(AR_QFMT(GS_LIN_A8R8G8B8) == 0x0001122Au);

    /* Verify 720p quarter surface geometry via real gsurf_hdr (no stubbing) */
    struct gsurf qt;
    u32 w = 1280u, h = 720u, qw = w >> 1, qh = h >> 1;
    u32 qp16 = (qw * 2u + 63u) & ~63u;
    assert(qp16 == 1280u);
    assert(qp16 * qh == 460800u);
    assert(ar_page(qp16 * qh) == 462848u);

    assert(gsurf_hdr(&qt, GS_TEXTURE, GS_LIN_R5G6B5, 0x04000000u, qw, qh, qp16) == 1);
    qt.format = AR_QFMT(GS_LIN_R5G6B5);
    assert(qt.format == 0x0001112Au);
    assert(ar_pitch(&qt) == 1280u);
    assert(((qt.size >> 24) + 1u) * 64u == 1280u);
    assert((((qt.size >> 12) & 0xFFFu) + 1u) == 360u);
    assert(((qt.size & 0xFFFu) + 1u) == 640u);

    /* Verify 32-bit A/B geometry and savings delta */
    u32 qp32 = (qw * 4u + 63u) & ~63u;
    assert(qp32 == 2560u);
    assert(qp32 * qh == 921600u);
    assert(ar_page(qp32 * qh) - ar_page(qp16 * qh) == 458752u);

    /* Verify 480p quarter surface geometry via real gsurf_hdr */
    u32 qp480 = (320u * 2u + 63u) & ~63u;
    assert(qp480 == 640u);
    assert(qp480 * 240u == 153600u);
    assert(gsurf_hdr(&qt, GS_TEXTURE, GS_LIN_R5G6B5, 0x04000000u, 320u, 240u, qp480) == 1);
    assert(ar_pitch(&qt) == 640u);

    /* Verify RT 4, RT 5 (sun glow) and RT 6 (water ripple) remain 32-bit (fmt == 6) */
    assert(ar_rt[2].fmt == 6u);
    assert(ar_rt[3].fmt == 6u);
    assert(ar_rt[4].fmt == 6u);
}

static void test_invalid_qbpp_refusal(void)
{
    arena_act = 0;
    arena_on = 1;
    arena_st[AR_ST_FAIL] = 0;

    u8 bad_vals[] = { 0u, 1u, 3u, 8u };
    for (size_t i = 0; i < sizeof(bad_vals); i++) {
        ar_qbpp[1] = bad_vals[i];
        u32 prev_fail = arena_st[AR_ST_FAIL];
        u32 r = arena_switch(1280u, 720u);
        assert(r == 0u);
        assert(arena_st[AR_ST_FAIL] == prev_fail + 1u);
    }
    ar_qbpp[1] = 2u;
}

static void test_dither_and_const_alpha_guard(void)
{
    memset(g_fake_rs, 0, sizeof(g_fake_rs));
    g_fake_rs[65u] = 0u;          /* D3DRS_DITHERENABLE initially off */
    g_fake_rs[75u] = 0xFF804020u; /* D3DRS_BLENDCOLOR initially non-zero */
    g_setrs_calls = 0;

    arena_act = 1u;
    ar_qbpp_act = 2u;

    /* Entering mirror window enables dithering + constant alpha 0 */
    ar_q16_rs_sync(1u);
    assert(g_fake_rs[65u] == 1u);
    assert(g_fake_rs[75u] == 0u);
    assert(ar_q16_blend_map(0x304u) == 0x8003u); /* DESTALPHA -> CONSTALPHA (0) */
    assert(ar_q16_blend_map(0x305u) == 0x8004u); /* INVDESTALPHA -> INVCONSTALPHA (1) */
    assert(ar_q16_blend_map(0x302u) == 0x302u);  /* SRCALPHA unchanged */

    /* Repeated call in mirror window is idempotent */
    u32 calls_before = g_setrs_calls;
    ar_q16_rs_sync(1u);
    assert(g_setrs_calls == calls_before);

    /* Leaving mirror window restores exact saved render states */
    ar_q16_rs_sync(0u);
    assert(g_fake_rs[65u] == 0u);
    assert(g_fake_rs[75u] == 0xFF804020u);
    assert(ar_q16_blend_map(0x304u) == 0x304u);

    /* In 32-bit A/B mode (ar_qbpp_act == 4), mirror window does not touch render states */
    ar_qbpp_act = 4u;
    calls_before = g_setrs_calls;
    ar_q16_rs_sync(1u);
    assert(g_setrs_calls == calls_before);
    assert(g_fake_rs[65u] == 0u);
}

int main(void)
{
    (void)host_ar_g;
    (void)host_createtex;
    (void)host_getsurf;
    test_quarter_header_and_modes();
    test_invalid_qbpp_refusal();
    test_dither_and_const_alpha_guard();
    printf("test_arena_q16: ALL TESTS PASSED\n");
    return 0;
}
