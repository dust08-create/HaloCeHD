package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #1376 Step 4 Slice 1: Production hosttest compiling REAL src/occ_hiz_v2.c +
// oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c, verifying:
//   (a) 5-level D16 Max-Z mip pyramid construction (64x32 -> 4x2) + 256x144 q downsample.
//   (b) Conservative visibility: near-plane, clamp, tie, inverted rect, invalid/camera-cut
//       invalidation, and 10,000 random AABBs (scalar + SSE1 4-wide) -> 0 false culls.
//   (c) True occlusion behind closer wall -> returns 0 + sets hiz_v2_vis_bit == 0.
//   (d) occ_v2_hiz (ELASTIC 0..12 KiB) & occ_v2_cache (Z_LRU 0..512 KiB / 4 MiB disk):
//       0 B menu mem_need(), grow -> synchronous direct reclaim shrink -> Z:\h720\occ\ reload.
//   (e) i686-elf-gcc -m32 -march=pentium3 -Os -mno-sse2: 0 __udivdi3, 0 SSE2 instructions.

const occHiZV2TestDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "memory.h"
#include "occ_hiz_v2.h"

/* ---- Real host-RAM L1 memory shim + real Ring-0 oxos_mm_v2_core.c forwarding ---- */
static uint8_t  host_hiz_ram[HIZ_CEIL_BYTES];
static uint8_t  host_cache_ram[HIZ_CACHE_CEIL_BYTES];
static uint32_t host_next_id = 1u;
static uint32_t host_l1_binds = 0u;
static uint32_t host_v2_active = 1u;
static void    *host_rng_ptr = 0;
static void    *host_fxs_ptr = 0;
static mem_rebind_fn host_rebind[4];
static void    *host_rebind_ctx[4];
static uint32_t host_granted[4];
static uint32_t host_pending_shrink[4];
static const oxos_mm_v2_api_t *g_v2_api;

void occ_cull_bind_rng(void *p) { host_rng_ptr = p; }
void occ_objects_bind_fxs(void *p) { host_fxs_ptr = p; }

uint32_t mem_bind_client(mem_handle_t *h, const mem_client_desc_t *d)
{
    uint32_t id = host_next_id++;
    uint8_t *buf = (d->client_id == HIZ_V2_ID_HIZ) ? host_hiz_ram : host_cache_ram;
    uint32_t sz = d->contract.req.target_bytes;
    host_l1_binds++;
    h->id = id;
    h->base_addr = (uint32_t)(uintptr_t)buf;
    h->granted_bytes = sz;
    h->peak_bytes = sz;
    h->status = (uint8_t)MEM_ST_GRANTED;
    h->lifetime = d->contract.req.lifetime;
    host_rebind[id & 3u] = d->on_rebind;
    host_rebind_ctx[id & 3u] = d->ctx;
    host_granted[id & 3u] = sz;
    host_pending_shrink[id & 3u] = 0u;
    if (d->on_rebind) d->on_rebind(buf, sz, d->ctx);
    return (uint32_t)MEM_ST_GRANTED;
}

void *mem_need(mem_handle_t *h, uint32_t need_elems)
{
    uint32_t s = h->id & 3u;
    uint32_t max_b = (s == 1u) ? HIZ_CEIL_BYTES : HIZ_CACHE_CEIL_BYTES;
    uint8_t *buf = (s == 1u) ? host_hiz_ram : host_cache_ram;
    if (!h->id) return 0;
    if (need_elems > max_b) need_elems = max_b;
    if (need_elems != host_granted[s]) {
        host_granted[s] = need_elems;
        h->granted_bytes = need_elems;
        if (host_rebind[s]) host_rebind[s](buf, need_elems, host_rebind_ctx[s]);
    }
    return buf;
}

void mem_release(mem_handle_t *h)
{
    uint32_t s = h->id & 3u;
    mem_rebind_fn cb = h->id ? host_rebind[s] : 0;
    void *ctx = host_rebind_ctx[s];
    host_rebind[s] = 0;
    host_granted[s] = 0u;
    host_pending_shrink[s] = 0u;
    memset(h, 0, sizeof(*h));
    if (cb) cb(0, 0u, ctx);
}

uint32_t mem_pending_shrink(const mem_handle_t *h)
{
    return (h && h->id) ? host_pending_shrink[h->id & 3u] : 0u;
}

uint32_t mem_v2_is_active(void) { return host_v2_active; }
void    *mem_tlsf_alloc_v2(uint32_t bytes) { return host_v2_active ? g_v2_api->tlsf_alloc(bytes) : 0; }
void     mem_tlsf_free_v2(void *ptr) { if (host_v2_active) g_v2_api->tlsf_free(ptr); }
uint32_t mem_bind_client_v2(uint32_t *h, const oxos_mm_contract_t *c, uint32_t init_b) { return g_v2_api->bind(h, c, init_b); }
void     mem_unbind_client_v2(uint32_t h) { g_v2_api->unbind(h); }
uint32_t mem_need_v2(uint32_t h, uint32_t live_b) { return g_v2_api->need(h, live_b); }
int      mem_disk_store_v2(uint32_t h, uint32_t key, const void *buf, uint32_t len) { return g_v2_api->disk_store(h, key, buf, len); }
uint32_t mem_disk_fetch_v2(uint32_t h, uint32_t key, void *dst, uint32_t cap) { return g_v2_api->disk_fetch(h, key, dst, cap); }

/* Simulated Z:\h720\occ\<map>.occ disk store for oxos_mm_v2 */
static uint8_t  z_disk_buf[65536];
static uint32_t z_disk_key, z_disk_len;

static int host_disk_w(void *ctx, uint32_t h, uint32_t key, const void *buf, uint32_t len)
{
    (void)ctx; (void)h;
    if (len > sizeof(z_disk_buf)) len = sizeof(z_disk_buf);
    memcpy(z_disk_buf, buf, len);
    z_disk_key = key;
    z_disk_len = len;
    return (int)len;
}

static uint32_t host_disk_r(void *ctx, uint32_t h, uint32_t key, void *dst, uint32_t cap)
{
    uint32_t n;
    (void)ctx; (void)h;
    if (key != z_disk_key || !z_disk_len) return 0u;
    n = z_disk_len < cap ? z_disk_len : cap;
    memcpy(dst, z_disk_buf, n);
    return n;
}

static int fails;
static void check(const char *name, int cond)
{
    if (!cond) {
        fprintf(stderr, "FAIL %s\n", name);
        fails++;
    }
}

static int brute_visible_64x32(const uint16_t *l0, int32_t x0, int32_t y0,
                               int32_t x1, int32_t y1, uint16_t min_z, uint8_t near_clip)
{
    int32_t x, y;
    if (near_clip || min_z == 0u) return 1;
    if (x1 < 0 || y1 < 0 || x0 >= (int32_t)HIZ_BASE_W || y0 >= (int32_t)HIZ_BASE_H) return 0;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= (int32_t)HIZ_BASE_W) x1 = (int32_t)HIZ_BASE_W - 1;
    if (y1 >= (int32_t)HIZ_BASE_H) y1 = (int32_t)HIZ_BASE_H - 1;
    if (x0 > x1 || y0 > y1) return 1;
    for (y = y0; y <= y1; y++)
        for (x = x0; x <= x1; x++)
            if (min_z <= l0[y * (int32_t)HIZ_BASE_W + x]) return 1;
    return 0;
}

static int brute_visible_zb256(const uint16_t *zb, float fx0, float fy0, float fx1, float fy1, float qn)
{
    int32_t x0, x1, y0, y1, x, y;
    float qm = qn * 1.02f + 2.0f;
    uint32_t need;
    if (qm >= 65535.0f || !(qm >= 0.0f)) return 1;
    if (fx1 < -2.0f || fy1 < -2.0f || fx0 > 258.0f || fy0 > 146.0f) return 0;
    x0 = (int32_t)fx0 - 1; x1 = (int32_t)fx1 + 1;
    y0 = (int32_t)fy0 - 1; y1 = (int32_t)fy1 + 1;
    if (x0 < 0) x0 = 0;
    if (x1 > 255) x1 = 255;
    if (y0 < 0) y0 = 0;
    if (y1 > 143) y1 = 143;
    if (x0 > x1 || y0 > y1) return 1;
    need = (uint32_t)(int32_t)qm;
    for (y = y0; y <= y1; y++)
        for (x = x0; x <= x1; x++)
            if (zb[y * 256 + x] <= need) return 1;
    return 0;
}

int main(void)
{
    static uint8_t  tlsf_pool[256 * 1024];
    static uint16_t zb256[256 * 144];
    static uint16_t pyr_buf[HIZ_TEXELS_ONE];
    hiz_v2_pyr_t pyr;
    uint32_t i, x, y, seed = 0x1376C0DEu;

    /* Initialize real Ring-0 oxos_mm_v2 with 256 KiB real TLSF backing + 768 KiB total budget + disk callbacks. */
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), 768u * 1024u);
    oxos_mm_v2_attach_disk(host_disk_w, host_disk_r, 0);
    g_v2_api = oxos_mm_v2_ops();

    /* (a) 5-level Max-Z mip pyramid construction from known depths + 256x144 q downsample. */
    for (i = 0u; i < HIZ_BASE_W * HIZ_BASE_H; i++) pyr_buf[i] = 0x2000u;
    pyr_buf[3u * HIZ_BASE_W + 5u] = 0x9000u;
    pyr_buf[30u * HIZ_BASE_W + 62u] = 0xE123u;
    hiz_v2_build_mips(pyr_buf, &pyr);
    check("mip_valid", pyr.valid == 1u);
    check("mip1_spike0", pyr.mip[1][1u * 32u + 2u] == 0x9000u);
    check("mip2_spike0", pyr.mip[2][0u * 16u + 1u] == 0x9000u);
    check("mip3_spike0", pyr.mip[3][0u * 8u + 0u] == 0x9000u);
    check("mip4_spike0", pyr.mip[4][0u * 4u + 0u] == 0x9000u);
    check("mip4_spike1", pyr.mip[4][1u * 4u + 3u] == 0xE123u);
    check("mip4_other_clean", pyr.mip[4][0u * 4u + 1u] == 0x2000u);

    /* (b) Conservative visibility invariants: NULL, invalid, near_clip, min_z==0, clamp, tie, inverted. */
    check("null_pyr_visible", hiz_v2_aabb_visible(0, 10, 10, 20, 20, 0xF000u, 0u) == 1);
    pyr.valid = 0u;
    check("invalid_pyr_visible", hiz_v2_aabb_visible(&pyr, 10, 10, 20, 20, 0xF000u, 0u) == 1);
    pyr.valid = 1u;
    check("near_clip_visible", hiz_v2_aabb_visible(&pyr, 16, 8, 24, 16, 0xF000u, 1u) == 1);
    check("min_z_zero_visible", hiz_v2_aabb_visible(&pyr, 16, 8, 24, 16, 0u, 0u) == 1);
    check("tie_visible", hiz_v2_aabb_visible(&pyr, 16, 8, 24, 16, 0x2000u, 0u) == 1);
    check("inverted_rect_visible", hiz_v2_aabb_visible(&pyr, 24, 16, 16, 8, 0xF000u, 0u) == 1);
    check("offscreen_left_culled", hiz_v2_aabb_visible(&pyr, -10, 4, -1, 10, 0x1000u, 0u) == 0);
    check("offscreen_right_culled", hiz_v2_aabb_visible(&pyr, 64, 4, 80, 10, 0x1000u, 0u) == 0);
    check("clamp_edge_straddle_visible", hiz_v2_aabb_visible(&pyr, -5, -3, 6, 4, 0x9000u, 0u) == 1);
    check("clamp_far_edge_visible", hiz_v2_aabb_visible(&pyr, 60, 28, 80, 40, 0xE123u, 0u) == 1);

    /* (c) True occlusion behind closer wall -> returns 0 + sets hiz_v2_vis_bit == 0. */
    check("true_occlusion_behind_wall", hiz_v2_aabb_visible(&pyr, 16, 8, 28, 18, 0x2001u, 0u) == 0);
    {
        hiz_v2_aabb4_t b4;
        /* Lane 0: occluded behind wall (0x2000); Lane 1: visible (0x1FFF); Lane 2: near-clipped; Lane 3: offscreen. */
        b4.x0[0] = 16.0f; b4.y0[0] = 8.0f;  b4.x1[0] = 28.0f; b4.y1[0] = 18.0f; b4.min_z[0] = 0x5000u; b4.near_clip[0] = 0u;
        b4.x0[1] = 16.0f; b4.y0[1] = 8.0f;  b4.x1[1] = 28.0f; b4.y1[1] = 18.0f; b4.min_z[1] = 0x1FFFu; b4.near_clip[1] = 0u;
        b4.x0[2] = 16.0f; b4.y0[2] = 8.0f;  b4.x1[2] = 28.0f; b4.y1[2] = 18.0f; b4.min_z[2] = 0xF000u; b4.near_clip[2] = 1u;
        b4.x0[3] = 65.0f; b4.y0[3] = 8.0f;  b4.x1[3] = 70.0f; b4.y1[3] = 18.0f; b4.min_z[3] = 0x1000u; b4.near_clip[3] = 0u;
        uint32_t m4 = hiz_v2_aabb_visible4(&pyr, &b4);
        check("sse1_batch4_mask", m4 == 0x6u); /* lanes 1 & 2 visible, lanes 0 & 3 culled */
        hiz_v2_vis_set(42u, (m4 >> 0) & 1u);
        hiz_v2_vis_set(43u, (m4 >> 1) & 1u);
        check("vis_bit_occluded_zero", hiz_v2_vis_bit(42u) == 0u);
        check("vis_bit_visible_one", hiz_v2_vis_bit(43u) == 1u);
    }

    /* (b2) 10,000 random screen-space AABBs over synthetic 64x32 depth buffer -> 0 false culls (scalar + SSE1 4-wide). */
    for (i = 0u; i < HIZ_BASE_W * HIZ_BASE_H; i++) {
        seed = seed * 1664525u + 1013904223u;
        pyr_buf[i] = (uint16_t)(seed >> 16);
    }
    for (y = 6u; y < 26u; y++)
        for (x = 12u; x < 44u; x++)
            pyr_buf[y * HIZ_BASE_W + x] = 0x3000u; /* closer wall */
    hiz_v2_build_mips(pyr_buf, &pyr);
    {
        uint32_t false_culls = 0u, true_culls = 0u, batch_mism = 0u;
        for (i = 0u; i < 10000u; i += 4u) {
            hiz_v2_aabb4_t b4;
            int exp4[4];
            for (uint32_t k = 0u; k < 4u; k++) {
                seed = seed * 1664525u + 1013904223u;
                int32_t rx0 = (int32_t)((seed >> 24) % 76u) - 6;
                int32_t ry0 = (int32_t)((seed >> 16) % 40u) - 4;
                int32_t rw  = (int32_t)((seed >> 8) & 31u);
                int32_t rh  = (int32_t)(seed & 15u);
                int32_t rx1 = rx0 + rw;
                int32_t ry1 = ry0 + rh;
                seed = seed * 1664525u + 1013904223u;
                uint16_t mz = (uint16_t)(seed >> 16);
                uint8_t nc = (uint8_t)(((seed & 31u) == 0u) ? 1u : 0u);
                int got = hiz_v2_aabb_visible(&pyr, rx0, ry0, rx1, ry1, mz, nc);
                int gt  = brute_visible_64x32(pyr_buf, rx0, ry0, rx1, ry1, mz, nc);
                if (gt == 1 && got == 0) false_culls++;
                if (gt == 0 && got == 0) true_culls++;
                b4.x0[k] = (float)rx0; b4.y0[k] = (float)ry0;
                b4.x1[k] = (float)rx1; b4.y1[k] = (float)ry1;
                b4.min_z[k] = mz; b4.near_clip[k] = nc;
                exp4[k] = got;
            }
            uint32_t m4 = hiz_v2_aabb_visible4(&pyr, &b4);
            for (uint32_t k = 0u; k < 4u; k++)
                if ((int)((m4 >> k) & 1u) != exp4[k]) batch_mism++;
        }
        check("fuzz_10k_zero_false_culls", false_culls == 0u);
        check("fuzz_10k_real_culls_exist", true_culls > 500u);
        check("fuzz_10k_sse1_batch4_exact", batch_mism == 0u);
    }

    /* (d) Memory contracts: 0 B menu -> active grow -> live ingest + camera cut -> sync reclaim shrink -> Z: reload. */
    check("menu_zero_bytes_start", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
    check("menu_hiz_zero", g_hiz_v2.hiz_bytes == 0u && g_hiz_v2.hiz_slot.granted_b == 0u);
    check("menu_cache_zero", g_hiz_v2.cache_bytes == 0u && g_hiz_v2.cache_slot.granted_b == 0u);

    /* Activate on map 0xB30 with 128 KiB priors — MUST allocate ONLY via Ring-0 oxos_mm_v2 (0 legacy L1 binds!). */
    check("active_bind_ok", hiz_v2_mem_sync(1u, 0xB30u, 131072u) == 1u);
    check("no_double_alloc_when_v2_active", host_l1_binds == 0u);
    check("active_hiz_12k", g_hiz_v2.hiz_buf != 0 && g_hiz_v2.hiz_bytes == HIZ_CEIL_BYTES && g_hiz_v2.hiz_slot.granted_b == HIZ_CEIL_BYTES);
    check("active_cache_128k", g_hiz_v2.cache_buf != 0 && g_hiz_v2.cache_bytes == 131072u && g_hiz_v2.cache_slot.granted_b == 131072u);
    check("active_rng_fxs_bound", host_rng_ptr != 0 && host_fxs_ptr != 0);

    /* Camera frame_begin + live 256x144 occ_zb ingest + 2,000-box zero-false-cull check vs full 256x144 ground truth. */
    {
        float p0[3] = { 10.0f, 20.0f, 5.0f }, f0[3] = { 1.0f, 0.0f, 0.0f };
        float p1[3] = { 10.5f, 20.0f, 5.0f }, f1[3] = { 0.99f, 0.14f, 0.0f };
        float p2[3] = { 99.0f, 20.0f, 5.0f }; /* teleport > 4 units */
        hiz_v2_frame_begin(p0, f0, 1u);
        check("frame1_first_is_cut", g_hiz_v2.cam_cut == 1u);
        check("frame1_vis_bits_default_visible", hiz_v2_vis_bit(123u) == 1u);

        for (i = 0u; i < 256u * 144u; i++) zb256[i] = 1000u; /* open far */
        for (y = 20u; y < 120u; y++)
            for (x = 40u; x < 180u; x++)
                zb256[y * 256u + x] = 40000u; /* near wall in reciprocal q */
        hiz_v2_ingest_zb(zb256);
        check("ingest_sets_valid", hiz_v2_cur_pyr()->valid == 1u);
        check("query_occ_box_wall_culls", hiz_v2_query_occ_box(80.0f, 50.0f, 120.0f, 80.0f, 20000.0f) == 0);
        check("query_occ_box_in_front_visible", hiz_v2_query_occ_box(80.0f, 50.0f, 120.0f, 80.0f, 45000.0f) == 1);

        uint32_t zb_false = 0u;
        for (i = 0u; i < 2000u; i++) {
            seed = seed * 1664525u + 1013904223u;
            float fx0 = (float)((seed >> 24) % 256u);
            float fy0 = (float)((seed >> 16) % 144u);
            float fx1 = fx0 + (float)((seed >> 8) & 63u);
            float fy1 = fy0 + (float)(seed & 31u);
            float qn  = (float)((seed >> 12) & 0xFFFFu);
            int got = hiz_v2_query_occ_box(fx0, fy0, fx1, fy1, qn);
            int gt  = brute_visible_zb256(zb256, fx0, fy0, fx1, fy1, qn);
            if (gt == 1 && got == 0) zb_false++;
        }
        check("zb256_2k_zero_false_culls", zb_false == 0u);

        /* Continuous motion keeps prior pyramid valid; teleport invalidates it -> all visible. */
        hiz_v2_frame_begin(p1, f1, 2u);
        check("frame2_smooth_no_cut", g_hiz_v2.cam_cut == 0u);
        check("frame2_prev_pyr_kept_valid", g_hiz_v2.pyr[1].valid == 1u);
        hiz_v2_ingest_zb(zb256);
        hiz_v2_frame_begin(p2, f1, 3u);
        check("frame3_teleport_sets_cut", g_hiz_v2.cam_cut == 1u);
        check("frame3_teleport_invalidates_prev", g_hiz_v2.pyr[0].valid == 0u);
        check("frame3_unbuilt_cur_is_visible", hiz_v2_query_occ_box(60.0f, 40.0f, 140.0f, 100.0f, 20000.0f) == 1);
    }

    /* Re-ingest so pyr[cur_idx].valid == 1 right before Ring-0 direct reclaim shrink-to-0! */
    hiz_v2_ingest_zb(zb256);
    check("pre_reclaim_pyr_valid", g_hiz_v2.pyr[g_hiz_v2.cur_idx & 1u].valid == 1u);

    /* Stamp visibility prior payload into occ_v2_cache, run Ring-0 direct synchronous reclaim -> spill to Z: -> REAL free & unbind! */
    {
        static const uint8_t payload[64] = "HIZ2_CONSERVATIVE_CLUSTER_PORTAL_PRIORS_B30_VERIFIED_SLICE1_OK!";
        uint8_t rd[64];
        oxos_mm_ledger_t led;
        memcpy(g_hiz_v2.cache_buf + HIZ_CACHE_PRIORS_OFF, payload, sizeof(payload));
        uint32_t freed = g_v2_api->reclaim_sync(131072u + HIZ_CEIL_BYTES, 60u);
        g_v2_api->ledger(&led);
        check("direct_reclaim_freed_both", freed >= 131072u + HIZ_CEIL_BYTES);
        check("reclaim_spilled_to_z", g_hiz_v2.disk_spills >= 1u);
        check("reclaim_cache_at_zero_floor", g_hiz_v2.cache_slot.granted_b == 0u);
        check("reclaim_hiz_at_zero_floor", g_hiz_v2.hiz_slot.granted_b == 0u);
        /* Non-tautological shrink-to-0 invariants: real pointers cleared, rng/fxs unbound, pyramids invalidated, TLSF freed! */
        check("reclaim_clears_hiz_buf", g_hiz_v2.hiz_buf == 0 && g_hiz_v2.hiz_bytes == 0u);
        check("reclaim_clears_cache_buf", g_hiz_v2.cache_buf == 0 && g_hiz_v2.cache_bytes == 0u);
        check("reclaim_unbinds_rng_fxs", host_rng_ptr == 0 && host_fxs_ptr == 0);
        check("reclaim_clears_pyr_valid", g_hiz_v2.pyr[0].valid == 0u && g_hiz_v2.pyr[1].valid == 0u);
        check("reclaim_tlsf_freed_to_zero", led.tlsf_used_b == 0u);
        check("reclaim_query_falls_back_visible", hiz_v2_query_occ_box(80.0f, 50.0f, 120.0f, 80.0f, 20000.0f) == 1);

        /* Ring-0 inflate_free_pages re-grows and rebinds BOTH buffers without touching legacy L1! */
        uint32_t regrown = g_v2_api->inflate_free_pages();
        check("inflate_regrew_both", regrown >= 131072u + HIZ_CEIL_BYTES);
        check("inflate_rebound_ptrs", g_hiz_v2.hiz_buf != 0 && g_hiz_v2.cache_buf != 0 && host_rng_ptr != 0 && host_fxs_ptr != 0);
        check("inflate_still_zero_l1_binds", host_l1_binds == 0u);

        memset(rd, 0, sizeof(rd));
        uint32_t got = hiz_v2_cache_fetch_z(0xB30u, rd, sizeof(rd));
        check("z_reload_ok", got == sizeof(rd) && memcmp(rd, payload, sizeof(payload)) == 0);
        check("z_reload_counter", g_hiz_v2.disk_fetches >= 1u);
    }

    /* Return to menu -> 0 B held on Ring-0 v2, pointers NULL, TLSF used == 0. */
    {
        oxos_mm_ledger_t led;
        check("menu_release_zero", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
        g_v2_api->ledger(&led);
        check("menu_final_hiz_zero", g_hiz_v2.hiz_buf == 0 && g_hiz_v2.hiz_bytes == 0u && g_hiz_v2.hiz_slot.granted_b == 0u);
        check("menu_final_cache_zero", g_hiz_v2.cache_buf == 0 && g_hiz_v2.cache_bytes == 0u && g_hiz_v2.cache_slot.granted_b == 0u);
        check("menu_final_rng_fxs_null", host_rng_ptr == 0 && host_fxs_ptr == 0);
        check("menu_final_tlsf_zero", led.tlsf_used_b == 0u);
    }

    /* Verify Cerbios/stock kernel fallback (!mem_v2_is_active): binds ONLY via legacy L1, then releases cleanly to 0 B. */
    host_v2_active = 0u;
    check("cerbios_fallback_bind_ok", hiz_v2_mem_sync(1u, 0xC40u, HIZ_CACHE_TARGET_BYTES) == 1u);
    check("cerbios_fallback_used_l1", host_l1_binds == 2u && g_hiz_v2.hiz_buf != 0 && g_hiz_v2.cache_buf != 0 && host_rng_ptr != 0 && host_fxs_ptr != 0);
    check("cerbios_fallback_release_ok", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
    check("cerbios_fallback_cleared", g_hiz_v2.hiz_buf == 0 && g_hiz_v2.cache_buf == 0 && host_rng_ptr == 0 && host_fxs_ptr == 0);

    if (fails) return 1;
    puts("ok");
    return 0;
}
`

func TestHiZV2ConservativeNoFalseCull(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	rootDir, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	srcDir := filepath.Join(rootDir, "src")
	mmV2C := filepath.Join(rootDir, "oxos", "kernel", "modules", "mm_v2", "oxos_mm_v2_core.c")
	hizV2C := filepath.Join(srcDir, "occ_hiz_v2.c")

	dir := t.TempDir()
	drvPath := filepath.Join(dir, "occ_hiz_v2_driver.c")
	if err := os.WriteFile(drvPath, []byte(occHiZV2TestDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "occ_hiz_v2_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}

	flags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_HIZ_V2_HOSTTEST", "-DH7_HIZ_V2_CUSTOM_BIND_HOOKS", "-DH7_MM_HOSTTEST",
		"-I", srcDir,
		hizV2C, mmV2C, drvPath, "-o", exe,
	}
	if out, err := exec.Command(cc, flags...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}

	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("output = %q, want ok", got)
	}

	// (e) Verify Pentium III ISA cleanliness with i686-elf-gcc -m32 -march=pentium3 -Os -mno-sse2:
	// zero __udivdi3 and zero SSE2 instructions.
	crossCC := "i686-elf-gcc"
	if _, err := exec.LookPath(crossCC); err != nil {
		crossCC = cc
	}
	asmPath := filepath.Join(dir, "occ_hiz_v2.s")
	asmFlags := []string{
		"-m32", "-march=pentium3", "-Os", "-mno-sse2", "-ffreestanding", "-std=c11",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_HIZ_V2_HOSTTEST", "-DH7_MM_HOSTTEST",
		"-I", srcDir,
		"-S", hizV2C, "-o", asmPath,
	}
	if crossCC == cc {
		asmFlags = []string{
			"-Os", "-msse", "-mno-sse2", "-std=c11",
			"-Wall", "-Wextra", "-Werror",
			"-DH7_HIZ_V2_HOSTTEST", "-DH7_MM_HOSTTEST",
			"-I", srcDir,
			"-S", hizV2C, "-o", asmPath,
		}
	}
	if out, err := exec.Command(crossCC, asmFlags...).CombinedOutput(); err != nil {
		t.Fatalf("%s asm emit failed: %v\n%s", crossCC, err, out)
	}
	asmBytes, err := os.ReadFile(asmPath)
	if err != nil {
		t.Fatal(err)
	}
	asm := string(asmBytes)
	bannedRe := regexp.MustCompile(`\b(__udivdi3|__divdi3|__umoddi3|cvttps2dq|cvtdq2ps|movdqa|movdqu|addpd|subpd|mulpd|divpd|addsd|subsd|mulsd|divsd|cvtsd2ss|cvtss2sd|pmuludq|paddq|psubq|pshufd|pslldq|psrldq|punpcklqdq)\b`)
	if m := bannedRe.FindString(asm); m != "" {
		t.Fatalf("src/occ_hiz_v2.c emitted banned PIII/64-bit-div symbol or SSE2 op: %s", m)
	}
	// Ensure xmm pxor/por/pand (SSE2) are not emitted either (MMX uses %mm, SSE1 uses xorps/orps/andps).
	sse2XmmRe := regexp.MustCompile(`\b(pxor|por|pand|paddd|pminsw|pmaxsw)\b[^\n]*%xmm`)
	if m := sse2XmmRe.FindString(asm); m != "" {
		t.Fatalf("src/occ_hiz_v2.c emitted SSE2 xmm integer op: %s", m)
	}
}
