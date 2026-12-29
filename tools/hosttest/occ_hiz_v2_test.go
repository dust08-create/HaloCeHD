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

// #1376 Consolidated Hi-Z Culler v2 hosttest compiling REAL src/occ_hiz_v2.c +
// oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c over the single authoritative 4-level
// dual min+max pyramid (L1 128x72..L4 16x9, zero duplicate 64x32 pyramid), verifying:
//   (a) Conservative visibility over 256x144 reciprocal-q pyramid: NULL/invalid/near-clip/
//       need_q==0xFFFF/tie/inverted/clamp/offscreen/camera-cut invariants + 10,000 random
//       AABBs (scalar + PIII SSE1 4-wide) -> 0 false culls & exact scalar/batch parity.
//   (b) True occlusion behind nearer wall -> returns 0 + sets hiz_v2_vis_bit == 0.
//   (c) Pure Z_LRU occ_v2_cache (0..512 KiB RAM / 4 MiB Z:\h720\occ\<map>.occ, zero
//       transient rng/fxs, zero MEM_FLAG_FENCE_DEFER): 0 B menu -> Ring-0 grow (0 L1 binds)
//       -> direct synchronous reclaim shrink-to-0 & Z: spill -> inflate & Z: reload -> 0 B
//       menu -> Cerbios L1 fallback -> 0 B.
//   (d) i686-elf-gcc -m32 -march=pentium3 -Os -mno-sse2: 0 __udivdi3, 0 SSE2 instructions.

const occHiZV2TestDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "memory.h"
#include "occ_hiz_v2.h"

/* ---- Real host-RAM L1 memory shim + real Ring-0 oxos_mm_v2_core.c forwarding ---- */
static uint8_t  host_cache_ram[HIZ_CACHE_CEIL_BYTES];
static uint32_t host_next_id = 1u;
static uint32_t host_l1_binds = 0u;
static uint32_t host_v2_active = 1u;
static mem_rebind_fn host_rebind[4];
static void    *host_rebind_ctx[4];
static uint32_t host_granted[4];
static const oxos_mm_v2_api_t *g_v2_api;

uint32_t mem_bind_client(mem_handle_t *h, const mem_client_desc_t *d)
{
    uint32_t id = host_next_id++;
    uint32_t sz = d->contract.req.target_bytes;
    host_l1_binds++;
    h->id = id;
    h->base_addr = (uint32_t)(uintptr_t)host_cache_ram;
    h->granted_bytes = sz;
    h->peak_bytes = sz;
    h->status = (uint8_t)MEM_ST_GRANTED;
    h->lifetime = d->contract.req.lifetime;
    host_rebind[id & 3u] = d->on_rebind;
    host_rebind_ctx[id & 3u] = d->ctx;
    host_granted[id & 3u] = sz;
    if (d->on_rebind) d->on_rebind(host_cache_ram, sz, d->ctx);
    return (uint32_t)MEM_ST_GRANTED;
}

void *mem_need(mem_handle_t *h, uint32_t need_elems)
{
    uint32_t s = h->id & 3u;
    if (!h->id) return 0;
    if (need_elems > HIZ_CACHE_CEIL_BYTES) need_elems = HIZ_CACHE_CEIL_BYTES;
    if (need_elems != host_granted[s]) {
        host_granted[s] = need_elems;
        h->granted_bytes = need_elems;
        if (host_rebind[s]) host_rebind[s](host_cache_ram, need_elems, host_rebind_ctx[s]);
    }
    return host_cache_ram;
}

void mem_release(mem_handle_t *h)
{
    uint32_t s = h->id & 3u;
    mem_rebind_fn cb = h->id ? host_rebind[s] : 0;
    void *ctx = host_rebind_ctx[s];
    host_rebind[s] = 0;
    host_granted[s] = 0u;
    memset(h, 0, sizeof(*h));
    if (cb) cb(0, 0u, ctx);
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

static void ref_down2(const uint16_t *smn, const uint16_t *smx, uint16_t *dmn, uint16_t *dmx, int sw, int sh)
{
    int y, x, dw = sw >> 1, dh = sh >> 1;
    for (y = 0; y < dh; y++) {
        const uint16_t *r0n = smn + (y * 2) * sw, *r1n = r0n + sw;
        const uint16_t *r0x = smx + (y * 2) * sw, *r1x = r0x + sw;
        for (x = 0; x < dw; x++) {
            int sx = x * 2;
            uint16_t mn = r0n[sx];
            if (r0n[sx + 1] < mn) mn = r0n[sx + 1];
            if (r1n[sx]     < mn) mn = r1n[sx];
            if (r1n[sx + 1] < mn) mn = r1n[sx + 1];
            uint16_t mx = r0x[sx];
            if (r0x[sx + 1] > mx) mx = r0x[sx + 1];
            if (r1x[sx]     > mx) mx = r1x[sx];
            if (r1x[sx + 1] > mx) mx = r1x[sx + 1];
            dmn[y * dw + x] = mn;
            dmx[y * dw + x] = mx;
        }
    }
}

static void ref_build_pyr(const uint16_t *zb, uint16_t *hmin, uint16_t *hmax)
{
    ref_down2(zb, zb, hmin + 0, hmax + 0, 256, 144);
    ref_down2(hmin + 0, hmax + 0, hmin + 9216, hmax + 9216, 128, 72);
    ref_down2(hmin + 9216, hmax + 9216, hmin + 11520, hmax + 11520, 64, 36);
    ref_down2(hmin + 11520, hmax + 11520, hmin + 12096, hmax + 12096, 32, 18);
}

static int brute_visible_256(const uint16_t *zb, int32_t x0, int32_t y0,
                             int32_t x1, int32_t y1, uint16_t need_q, uint8_t near_clip)
{
    int32_t x, y;
    if (near_clip || need_q == 0xFFFFu) return 1;
    if (x1 < 0 || y1 < 0 || x0 >= 256 || y0 >= 144) return 0;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 > 255) x1 = 255;
    if (y1 > 143) y1 = 143;
    if (x0 > x1 || y0 > y1) return 1;
    for (y = y0; y <= y1; y++)
        for (x = x0; x <= x1; x++)
            if (zb[y * 256 + x] <= need_q) return 1;
    return 0;
}

int main(void)
{
    static uint8_t  tlsf_pool[256 * 1024];
    static uint16_t zb256[256 * 144];
    static uint16_t hmin[HIZ_PYR_TEXELS], hmax[HIZ_PYR_TEXELS];
    uint32_t i, x, y, seed = 0x1376C0DEu;

    /* Initialize real Ring-0 oxos_mm_v2 with 256 KiB real TLSF backing + 768 KiB total budget + disk callbacks. */
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), 768u * 1024u);
    oxos_mm_v2_attach_disk(host_disk_w, host_disk_r, 0);
    g_v2_api = oxos_mm_v2_ops();

    /* Build single authoritative 4-level dual min+max pyramid over synthetic 256x144 zb (nearer wall = 0xA000, sky hole = 0x1000). */
    for (i = 0u; i < 256u * 144u; i++) zb256[i] = 0xA000u;
    zb256[12u * 256u + 20u] = 0x1000u;  /* far/open pinhole */
    zb256[130u * 256u + 240u] = 0x0500u;
    ref_build_pyr(zb256, hmin, hmax);
    hiz_v2_bind_pyr(hmin, hmax, 1u);
    const hiz_v2_pyr_t *pyr = hiz_v2_cur_pyr();

    /* (a) Conservative visibility invariants: NULL, invalid, near_clip, need_q==0xFFFF, tie, inverted, offscreen, clamp. */
    check("pyr_valid", pyr->valid == 1u);
    check("null_pyr_visible", hiz_v2_aabb_visible(0, 40, 40, 80, 80, 0x2000u, 0u) == 1);
    hiz_v2_bind_pyr(0, 0, 0u);
    check("invalid_pyr_visible", hiz_v2_aabb_visible(pyr, 40, 40, 80, 80, 0x2000u, 0u) == 1);
    hiz_v2_bind_pyr(hmin, hmax, 1u);
    check("near_clip_visible", hiz_v2_aabb_visible(pyr, 40, 40, 80, 80, 0x2000u, 1u) == 1);
    check("need_max_visible", hiz_v2_aabb_visible(pyr, 40, 40, 80, 80, 0xFFFFu, 0u) == 1);
    check("tie_visible", hiz_v2_aabb_visible(pyr, 40, 40, 80, 80, 0xA000u, 0u) == 1);
    check("inverted_rect_visible", hiz_v2_aabb_visible(pyr, 80, 80, 40, 40, 0x2000u, 0u) == 1);
    check("offscreen_left_culled", hiz_v2_aabb_visible(pyr, -20, 10, -1, 40, 0xC000u, 0u) == 0);
    check("offscreen_right_culled", hiz_v2_aabb_visible(pyr, 256, 10, 280, 40, 0xC000u, 0u) == 0);
    check("clamp_edge_straddle_visible", hiz_v2_aabb_visible(pyr, -5, -3, 25, 18, 0x2000u, 0u) == 1);
    check("clamp_far_edge_visible", hiz_v2_aabb_visible(pyr, 235, 125, 280, 160, 0x1000u, 0u) == 1);

    /* (b) True occlusion behind nearer wall (0xA000 > 0x9FFF) -> returns 0 + sets hiz_v2_vis_bit == 0. */
    check("true_occlusion_behind_wall", hiz_v2_aabb_visible(pyr, 48, 48, 112, 96, 0x9FFFu, 0u) == 0);
    {
        hiz_v2_aabb4_t b4;
        /* Lane 0: occluded behind wall (need_q 0x5000 < 0xA000); Lane 1: in front (0xC000 > 0xA000); Lane 2: near-clipped; Lane 3: offscreen. */
        b4.x0[0] = 48.0f;  b4.y0[0] = 48.0f; b4.x1[0] = 112.0f; b4.y1[0] = 96.0f; b4.need_q[0] = 0x5000u; b4.near_clip[0] = 0u;
        b4.x0[1] = 48.0f;  b4.y0[1] = 48.0f; b4.x1[1] = 112.0f; b4.y1[1] = 96.0f; b4.need_q[1] = 0xC000u; b4.near_clip[1] = 0u;
        b4.x0[2] = 48.0f;  b4.y0[2] = 48.0f; b4.x1[2] = 112.0f; b4.y1[2] = 96.0f; b4.need_q[2] = 0x1000u; b4.near_clip[2] = 1u;
        b4.x0[3] = 260.0f; b4.y0[3] = 48.0f; b4.x1[3] = 280.0f; b4.y1[3] = 96.0f; b4.need_q[3] = 0xE000u; b4.near_clip[3] = 0u;
        uint32_t m4 = hiz_v2_aabb_visible4(pyr, &b4);
        check("sse1_batch4_mask", m4 == 0x6u); /* lanes 1 & 2 visible, lanes 0 & 3 culled */
        hiz_v2_vis_set(42u, (m4 >> 0) & 1u);
        hiz_v2_vis_set(43u, (m4 >> 1) & 1u);
        check("vis_bit_occluded_zero", hiz_v2_vis_bit(42u) == 0u);
        check("vis_bit_visible_one", hiz_v2_vis_bit(43u) == 1u);
    }

    /* (a2) 10,000 random screen-space AABBs over 256x144 depth buffer -> 0 false culls (scalar + SSE1 4-wide). */
    for (i = 0u; i < 256u * 144u; i++) {
        seed = seed * 1664525u + 1013904223u;
        zb256[i] = (uint16_t)(seed >> 16);
    }
    for (y = 24u; y < 116u; y++)
        for (x = 40u; x < 200u; x++)
            zb256[y * 256u + x] = 0xC000u; /* nearer wall in reciprocal q */
    ref_build_pyr(zb256, hmin, hmax);
    hiz_v2_bind_pyr(hmin, hmax, 1u);
    {
        uint32_t false_culls = 0u, true_culls = 0u, batch_mism = 0u;
        for (i = 0u; i < 10000u; i += 4u) {
            hiz_v2_aabb4_t b4;
            int exp4[4];
            for (uint32_t k = 0u; k < 4u; k++) {
                seed = seed * 1664525u + 1013904223u;
                int32_t rx0 = (int32_t)((seed >> 24) % 280u) - 12;
                int32_t ry0 = (int32_t)((seed >> 16) % 160u) - 8;
                int32_t rw  = (int32_t)((seed >> 8) & 63u);
                int32_t rh  = (int32_t)(seed & 31u);
                int32_t rx1 = rx0 + rw;
                int32_t ry1 = ry0 + rh;
                seed = seed * 1664525u + 1013904223u;
                uint16_t nq = (uint16_t)(seed >> 16);
                uint8_t nc = (uint8_t)(((seed & 31u) == 0u) ? 1u : 0u);
                int got = hiz_v2_aabb_visible(pyr, rx0, ry0, rx1, ry1, nq, nc);
                int gt  = brute_visible_256(zb256, rx0, ry0, rx1, ry1, nq, nc);
                if (gt == 1 && got == 0) false_culls++;
                if (gt == 0 && got == 0) true_culls++;
                b4.x0[k] = (float)rx0; b4.y0[k] = (float)ry0;
                b4.x1[k] = (float)rx1; b4.y1[k] = (float)ry1;
                b4.need_q[k] = nq; b4.near_clip[k] = nc;
                exp4[k] = got;
            }
            uint32_t m4 = hiz_v2_aabb_visible4(pyr, &b4);
            for (uint32_t k = 0u; k < 4u; k++)
                if ((int)((m4 >> k) & 1u) != exp4[k]) batch_mism++;
        }
        check("fuzz_10k_zero_false_culls", false_culls == 0u);
        check("fuzz_10k_real_culls_exist", true_culls > 1000u);
        check("fuzz_10k_sse1_batch4_exact", batch_mism == 0u);
    }

    /* Camera cut / frame_begin invalidates pyr.valid and resets vis_bits to all-1. */
    {
        float p0[3] = { 10.0f, 20.0f, 5.0f }, f0[3] = { 1.0f, 0.0f, 0.0f };
        float p1[3] = { 10.5f, 20.0f, 5.0f }, f1[3] = { 0.99f, 0.14f, 0.0f };
        float p2[3] = { 99.0f, 20.0f, 5.0f }; /* teleport > 4 units */
        hiz_v2_frame_begin(p0, f0, 1u);
        check("frame1_first_is_cut", g_hiz_v2.cam_cut == 1u);
        check("frame1_pyr_invalid_until_bind", pyr->valid == 0u);
        check("frame1_vis_bits_default_visible", hiz_v2_vis_bit(42u) == 1u);
        hiz_v2_frame_begin(p1, f1, 2u);
        check("frame2_smooth_no_cut", g_hiz_v2.cam_cut == 0u);
        hiz_v2_frame_begin(p2, f1, 3u);
        check("frame3_teleport_sets_cut", g_hiz_v2.cam_cut == 1u);
    }

    /* (c) Pure Z_LRU occ_v2_cache (persistent per-map priors ONLY, offset 0, zero transient rng/fxs): */
    check("menu_zero_bytes_start", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
    check("menu_cache_zero", g_hiz_v2.cache_bytes == 0u && g_hiz_v2.cache_slot.granted_b == 0u);

    /* Activate on map 0xB30 with 128 KiB priors — MUST allocate ONLY via Ring-0 oxos_mm_v2 (0 legacy L1 binds!). */
    check("active_bind_ok", hiz_v2_mem_sync(1u, 0xB30u, 131072u) == 1u);
    check("no_double_alloc_when_v2_active", host_l1_binds == 0u);
    check("active_cache_128k", g_hiz_v2.cache_buf != 0 && g_hiz_v2.cache_bytes == 131072u && g_hiz_v2.cache_slot.granted_b == 131072u);

    /* Stamp visibility prior payload at offset 0 of occ_v2_cache -> Ring-0 direct synchronous reclaim -> Z: spill & TLSF free! */
    {
        static const uint8_t payload[64] = "HIZ2_CONSERVATIVE_CLUSTER_PORTAL_PRIORS_B30_PURE_Z_LRU_OK_SL2!!";
        uint8_t rd[64];
        oxos_mm_ledger_t led;
        memcpy(g_hiz_v2.cache_buf, payload, sizeof(payload));
        uint32_t freed = g_v2_api->reclaim_sync(131072u, 60u);
        g_v2_api->ledger(&led);
        check("direct_reclaim_freed_cache", freed >= 131072u);
        check("reclaim_spilled_to_z", g_hiz_v2.disk_spills >= 1u);
        check("reclaim_cache_at_zero_floor", g_hiz_v2.cache_slot.granted_b == 0u);
        check("reclaim_clears_cache_buf", g_hiz_v2.cache_buf == 0 && g_hiz_v2.cache_bytes == 0u);
        check("reclaim_tlsf_freed_to_zero", led.tlsf_used_b == 0u);

        /* Ring-0 inflate_free_pages re-grows and rebinds cache_buf without touching legacy L1! */
        uint32_t regrown = g_v2_api->inflate_free_pages();
        check("inflate_regrew_cache", regrown >= 131072u);
        check("inflate_rebound_ptr", g_hiz_v2.cache_buf != 0);
        check("inflate_still_zero_l1_binds", host_l1_binds == 0u);

        memset(rd, 0, sizeof(rd));
        uint32_t got = hiz_v2_cache_fetch_z(0xB30u, rd, sizeof(rd));
        check("z_reload_ok", got == sizeof(rd) && memcmp(rd, payload, sizeof(payload)) == 0);
        check("z_reload_counter", g_hiz_v2.disk_fetches >= 1u);
    }

    /* Return to menu -> 0 B held on Ring-0 v2, pointer NULL, TLSF used == 0. */
    {
        oxos_mm_ledger_t led;
        check("menu_release_zero", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
        g_v2_api->ledger(&led);
        check("menu_final_cache_zero", g_hiz_v2.cache_buf == 0 && g_hiz_v2.cache_bytes == 0u && g_hiz_v2.cache_slot.granted_b == 0u);
        check("menu_final_tlsf_zero", led.tlsf_used_b == 0u);
    }

    /* Verify Cerbios/stock kernel fallback (!mem_v2_is_active): binds ONLY via legacy L1, then releases cleanly to 0 B. */
    host_v2_active = 0u;
    check("cerbios_fallback_bind_ok", hiz_v2_mem_sync(1u, 0xC40u, HIZ_CACHE_TARGET_BYTES) == 1u);
    check("cerbios_fallback_used_l1", host_l1_binds == 1u && g_hiz_v2.cache_buf != 0);
    check("cerbios_fallback_release_ok", hiz_v2_mem_sync(0u, 0u, 0u) == 0u);
    check("cerbios_fallback_cleared", g_hiz_v2.cache_buf == 0);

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
		"-DH7_HIZ_V2_HOSTTEST", "-DH7_MM_HOSTTEST",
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

	// (d) Verify Pentium III ISA cleanliness with i686-elf-gcc -m32 -march=pentium3 -Os -mno-sse2:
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
	sse2XmmRe := regexp.MustCompile(`\b(pxor|por|pand|paddd|pminsw|pmaxsw)\b[^\n]*%xmm`)
	if m := sse2XmmRe.FindString(asm); m != "" {
		t.Fatalf("src/occ_hiz_v2.c emitted SSE2 xmm integer op: %s", m)
	}
}
