package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1380 + #1295: Real production hosttest compiling oxos/kernel/modules/mm_v2/*.c AND src/memory.c
// under -O2 -msse -mno-sse2 -Wall -Wextra -Werror.
const mmV2DriverC = `
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define H7_MM_HOSTTEST 1
#define H7_MEMORY_HOSTTEST 1
#include "oxos_mm_v2.h"
#include "oxos_mm_v2_buddy.c"
#include "oxos_mm_v2_zslab.c"
#include "oxos_mm_v2_zram.c"
#include "oxos_mm_v2_ksm.c"
#include "memory.c"

static uint32_t g_rng = 0x9E3779B9u;
static uint32_t next_rng(void) { g_rng = g_rng * 1664525u + 1013904223u; return g_rng; }

/* ---- Core contract callbacks ---- */
typedef struct {
    uint32_t granted;
    uint32_t live_need;
    uint32_t grows;
    uint32_t shrinks;
    uint32_t spills;
} cli_state_t;

static uint32_t cli_need_cb(void *ctx) { return ((cli_state_t *)ctx)->live_need; }
static uint32_t cli_grow_cb(void *base, uint32_t new_b, void *ctx) {
    (void)base;
    cli_state_t *s = (cli_state_t *)ctx;
    s->granted = new_b;
    s->grows++;
    return new_b;
}
static uint32_t cli_shrink_cb(void *base, uint32_t new_b, void *ctx) {
    (void)base;
    cli_state_t *s = (cli_state_t *)ctx;
    s->granted = new_b;
    s->shrinks++;
    return new_b;
}
static uint32_t cli_spill_cb(void *base, uint32_t bytes, void *ctx) {
    (void)base; (void)bytes;
    cli_state_t *s = (cli_state_t *)ctx;
    s->spills++;
    return bytes;
}

/* ---- Buddy compactor callback ---- */
typedef struct { void *ptr; uint32_t g; int n; } buddy_rctx_t;
static void buddy_on_rb(void *p, uint32_t g, void *v) {
    buddy_rctx_t *r = (buddy_rctx_t *)v;
    r->ptr = p; r->g = g; r->n++;
}

/* ---- Z: slab mock VFS ---- */
typedef struct { char p[32]; uint8_t d[256]; uint32_t n; int u; } zslab_vf_t;
static zslab_vf_t g_vfs[8];
static int vfs_w(const char *p, const void *b, uint32_t n, uint32_t *us, void *io) {
    (void)io; *us = 1000u;
    for (int i = 0; i < 8; ++i) {
        if (!g_vfs[i].u || strcmp(g_vfs[i].p, p) == 0) {
            strncpy(g_vfs[i].p, p, 31); g_vfs[i].p[31] = '\0';
            memcpy(g_vfs[i].d, b, n); g_vfs[i].n = n; g_vfs[i].u = 1;
            return 1;
        }
    }
    return 0;
}
static int vfs_r(const char *p, void *b, uint32_t c, uint32_t *n, uint32_t *us, void *io) {
    (void)io; *us = 500u;
    for (int i = 0; i < 8; ++i) {
        if (g_vfs[i].u && strcmp(g_vfs[i].p, p) == 0 && g_vfs[i].n <= c) {
            memcpy(b, g_vfs[i].d, g_vfs[i].n); *n = g_vfs[i].n;
            return 1;
        }
    }
    return 0;
}
static void vfs_u(const char *p, void *io) {
    (void)io;
    for (int i = 0; i < 8; ++i) if (g_vfs[i].u && strcmp(g_vfs[i].p, p) == 0) g_vfs[i].u = 0;
}

/* Bridge callbacks wiring core disk_store/disk_fetch to zslab_ring_t */
static uint8_t g_zslab_scr[256];
static int disk_bridge_w(void *ctx, uint32_t h, uint32_t key, const void *buf, uint32_t len) {
    (void)h;
    return zslab_spill((zslab_ring_t *)ctx, "mmv2", key, buf, len, g_zslab_scr, sizeof(g_zslab_scr));
}
static uint32_t disk_bridge_r(void *ctx, uint32_t h, uint32_t key, void *dst, uint32_t cap) {
    (void)h;
    return zslab_reload((zslab_ring_t *)ctx, key, dst, cap, g_zslab_scr, sizeof(g_zslab_scr));
}

/* ---- ZRAM page pool & Z: swap mock ---- */
static uint8_t g_zram_pages[32][4096] __attribute__((aligned(16)));
static uint8_t g_zram_page_used[32];
static uint32_t g_zram_live_pages;
static void *mock_pg_alloc(void *ctx) {
    (void)ctx;
    for (uint32_t i = 0u; i < 32u; ++i) {
        if (!g_zram_page_used[i]) {
            g_zram_page_used[i] = 1u;
            g_zram_live_pages++;
            return g_zram_pages[i];
        }
    }
    return NULL;
}
static void mock_pg_free(void *pg, void *ctx) {
    (void)ctx;
    for (uint32_t i = 0u; i < 32u; ++i) {
        if (g_zram_pages[i] == (uint8_t *)pg && g_zram_page_used[i]) {
            g_zram_page_used[i] = 0u;
            g_zram_live_pages--;
            return;
        }
    }
}

static uint8_t g_zswap_disk[ZRAM_MAX_SLOTS][4096];
static uint32_t g_zswap_len[ZRAM_MAX_SLOTS];
static int mock_zswap_w(uint32_t slot, const void *b, uint32_t n, void *io) {
    (void)io;
    if (slot >= ZRAM_MAX_SLOTS || n > 4096u) return 0;
    memcpy(g_zswap_disk[slot], b, n);
    g_zswap_len[slot] = n;
    return 1;
}
static int mock_zswap_r(uint32_t slot, void *b, uint32_t c, uint32_t *o, void *io) {
    (void)io;
    if (slot >= ZRAM_MAX_SLOTS || g_zswap_len[slot] == 0u || g_zswap_len[slot] > c) return 0;
    memcpy(b, g_zswap_disk[slot], g_zswap_len[slot]);
    *o = g_zswap_len[slot];
    return 1;
}

static void ksm_on_free(uint32_t p, void *c) { (void)p; (*(uint32_t *)c)++; }
static void ksm_on_remap(uint32_t v, uint32_t p, void *c) { (void)v; (void)p; (void)c; }

int main(void) {
    static uint8_t tlsf_pool[2u << 20] __attribute__((aligned(16)));
    const oxos_mm_v2_api_t *ops = oxos_mm_v2_ops();

    /* 1. Canonical ABI + ordinal 453 + single boot-detected mem_limit_bytes (118 MiB release cap) */
    assert(ops->abi_ver == OXOS_MM_V2_ABI_VER);
    assert(ops->struct_size == sizeof(oxos_mm_v2_api_t));
    assert(OXOS_MM_V2_ORDINAL == 453u);
    assert(MM_CLS_Z_LRU == 0 && MM_CLS_PINNED_DMA == 4);

    /* 64 MiB console preserves 64 MiB; 128 MiB release clamps to 118 MiB */
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), 64u << 20);
    assert(oxos_mm_v2_mem_limit_bytes() == (64u << 20));
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), 128u << 20);
    assert(oxos_mm_v2_mem_limit_bytes() == OXOS_MM_REL_CAP_B);

    /* 2. O(1) TLSF 50k stress + 0 B unaccounted ledger */
    void *ptrs[256] = {0};
    for (int i = 0; i < 50000; ++i) {
        uint32_t k = next_rng() & 255u;
        if (ptrs[k]) {
            ops->tlsf_free(ptrs[k]);
            ptrs[k] = NULL;
        } else {
            ptrs[k] = ops->tlsf_alloc(16u + (next_rng() % 4096u));
            assert(ptrs[k] != NULL);
        }
    }
    for (int k = 0; k < 256; ++k) if (ptrs[k]) ops->tlsf_free(ptrs[k]);
    oxos_mm_ledger_t ld;
    ops->ledger(&ld);
    assert(ld.tlsf_used_b == 0u && ld.unaccounted_b == 0u && ld.mem_limit_b == OXOS_MM_REL_CAP_B);

    /* 3. Unified Floor->Ceiling inflate/deflate + keep_score + PSI refault guard + PINNED immunity */
    cli_state_t st_pin = { 90u<<20, 90u<<20, 0, 0, 0 };
    cli_state_t st_a   = { 8u<<20,  12u<<20, 0, 0, 0 }; /* Z_LRU, low visual impact, lower perf */
    cli_state_t st_b   = { 8u<<20,  12u<<20, 0, 0, 0 }; /* ELASTIC, slightly higher score */
    cli_state_t st_c   = { 1u<<20,  20u<<20, 0, 0, 0 }; /* greedy inflator consumer */
    /* UCP: cost = LIVE profiler us (pf_stage -> pf_us[] via oxos_mm_v2_sync_pf_us); importance = shared parent-feature rating (no static perf constants) */
    oxos_mm_contract_t c_pin = { .floor_b = 90u<<20, .ceil_b = 90u<<20, .cls = MM_CLS_PINNED_DMA, .ctx = &st_pin };
    oxos_mm_contract_t c_a   = { .floor_b = 64u<<10, .ceil_b = 12u<<20, .step_b = 512u<<10, .disk_max_b = 4u<<20, .cls = MM_CLS_Z_LRU,   .pf_stage = 1, .parent_feat = MM_FEAT_UI,
                                 .live_need = cli_need_cb, .grow = cli_grow_cb, .shrink = cli_shrink_cb, .spill_z = cli_spill_cb, .ctx = &st_a };
    oxos_mm_contract_t c_b   = { .floor_b = 64u<<10, .ceil_b = 12u<<20, .step_b = 512u<<10, .cls = MM_CLS_ELASTIC, .pf_stage = 2, .parent_feat = MM_FEAT_FB,
                                 .live_need = cli_need_cb, .grow = cli_grow_cb, .shrink = cli_shrink_cb, .ctx = &st_b };
    oxos_mm_contract_t c_c   = { .floor_b = 64u<<10, .ceil_b = 24u<<20, .step_b = 4096u, .cls = MM_CLS_ELASTIC, .pf_stage = 3, .parent_feat = MM_FEAT_FB,
                                 .live_need = cli_need_cb, .grow = cli_grow_cb, .shrink = cli_shrink_cb, .ctx = &st_c };
    uint32_t hp = 0, ha = 0, hb = 0, hc = 0;
    assert(ops->bind(&hp, &c_pin, 90u<<20));
    assert(ops->bind(&ha, &c_a, 8u<<20));
    assert(ops->bind(&hb, &c_b, 8u<<20));
    assert(ops->bind(&hc, &c_c, 1u<<20));

    ops->set_gov_weights(200u, 100u, 1u);
    { static const uint32_t live_pf_us[3] = { 100u, 120u, 500u }; oxos_mm_v2_sync_pf_us(live_pf_us, 3u); } /* A < B < C live cost */
    /* First reclaim must hit lower-score Z_LRU client A and invoke spill_z + shrink, never PINNED */
    assert(ops->reclaim_sync(1u<<20, OXOS_MM_SCORE_UNLIM) >= (1u<<20));
    assert(st_a.spills >= 1u && st_a.shrinks >= 1u && st_a.granted == (7u<<20));
    assert(st_pin.shrinks == 0u);

    /* PSI refault guard: A refaults immediately after shrink -> keep_score jumps above B! */
    for (int m = 0; m < 8; ++m) ops->note_miss(ha);
    uint32_t a_before = st_a.granted;
    assert(ops->reclaim_sync(1u<<20, OXOS_MM_SCORE_UNLIM) >= (1u<<20));
    assert(st_b.shrinks >= 1u && st_b.granted == (7u<<20));
    assert(st_a.granted == a_before); /* protected from thrashing by PSI refault guard */

    /* Dynamic need() grow + deflate + greedy inflate leaving <= 16 KiB free reserve */
    assert(ops->need(hc, 4u<<20) == (4u<<20) && st_c.granted == (4u<<20));
    assert(ops->need(hc, 2u<<20) == (2u<<20) && st_c.granted == (2u<<20));
    st_c.live_need = 24u<<20;
    ops->set_gov_weights(200u, 100u, 0u);
    assert(ops->inflate_free_pages() > 0u);
    ops->ledger(&ld);
    assert(ld.free_b <= OXOS_MM_RESERVE_MAX && ld.unaccounted_b == 0u);

    /* 4. <64 MiB DMA Buddy + targeted page compactor */
    uint8_t *low = (uint8_t *)calloc(4096u, 4096u);
    uint8_t *hi  = (uint8_t *)calloc(2048u, 4096u);
    mm_v2_buddy_t *b = (mm_v2_buddy_t *)calloc(1u, sizeof(*b));
    assert(low && hi && b);
    mm_v2_buddy_init(b, low, 4096u, hi, 2048u);
    uint32_t pin_pfn = 0u, fb_pfn = 0u;
    assert(mm_v2_buddy_alloc_pfn(b, 11u, MM_PG_PINNED_DMA, 0u, &pin_pfn) && pin_pfn == 0u);
    buddy_rctx_t rc = {0};
    assert(mm_v2_buddy_bind_movable(b, 2u, MM_PG_RELOC_CPU, 64u, buddy_on_rb, NULL, &rc) >= 0);
    for (uint32_t i = 0u; i < 64u; ++i) ((uint8_t *)rc.ptr)[i] = (uint8_t)(0xA0u + i);
    void *fb = mm_v2_compact_dma_window(b, 11u, &fb_pfn);
    assert(fb != NULL && (fb_pfn & ((1u << 11) - 1u)) == 0u && b->compactions == 1u);
    assert(rc.n == 2 && (uint8_t *)rc.ptr >= hi && (uint8_t *)rc.ptr < hi + 2048u * 4096u);
    for (uint32_t i = 0u; i < 64u; ++i) assert(((uint8_t *)rc.ptr)[i] == (uint8_t)(0xA0u + i));
    free(b); free(hi); free(low);

    /* 5. Z: LRU slab + core disk_store/disk_fetch bridge */
    zslab_ring_t zr;
    zslab_init(&zr, 0xCAFEBABEu, 160u, vfs_w, vfs_r, vfs_u, NULL);
    oxos_mm_v2_attach_disk(disk_bridge_w, disk_bridge_r, &zr);
    char zout[64] = {0};
    assert(ops->disk_store(ha, 101u, "CLUSTER_PVS_A", 13u) == 1);
    assert(ops->disk_fetch(ha, 101u, zout, sizeof(zout)) == 13u && memcmp(zout, "CLUSTER_PVS_A", 13u) == 0);
    g_vfs[0].d[20] ^= 0xFFu; /* corrupt payload -> FNV-1a reject */
    assert(ops->disk_fetch(ha, 101u, zout, sizeof(zout)) == 0u && zr.crc_rejects == 1u);

    /* 6. Integrated #1295 WKdm-P3 zram/zswap: 0 B start, same_filled 0 B, incompressible reject, round-trip, Z: cold-tail writeback, telemetry */
    oxos_zram_ctx_t *z = (oxos_zram_ctx_t *)calloc(1u, sizeof(*z));
    assert(z != NULL);
    oxos_zram_init(z, 64u << 20, mock_pg_alloc, mock_pg_free, mock_zswap_w, mock_zswap_r, NULL);
    oxos_mm_v2_attach_zram_stats(oxos_zram_get_stats, z);

    /* Starts strictly at 0 B physically allocated (zero-floor) */
    oxos_zram_stats_t zs;
    ops->zram_stats(&zs);
    assert(zs.zram_phys_kb == 0u && g_zram_live_pages == 0u);
    assert(zs.dynamic_cap_b <= ((64u << 20) * 31u) / 100u);

    /* same_filled (all-zero AND constant 0x3F800000) -> 0 B slab RAM! */
    uint8_t pg_zero[4096], pg_const[4096], pg_game[4096], pg_vtx[4096], pg_rand[4096], pg_out[4096];
    memset(pg_zero, 0, sizeof(pg_zero));
    for (uint32_t i = 0u; i < 1024u; ++i) ((uint32_t *)pg_const)[i] = 0x3F800000u;
    assert(oxos_zram_store(z, 1u, pg_zero) == 1);
    assert(oxos_zram_store(z, 2u, pg_const) == 1);
    ops->zram_stats(&zs);
    assert(zs.same_filled_pages == 2u && zs.zram_phys_kb == 0u && g_zram_live_pages == 0u);
    assert(oxos_zram_load(z, 1u, pg_out) && memcmp(pg_out, pg_zero, 4096u) == 0);
    assert(oxos_zram_load(z, 2u, pg_out) && memcmp(pg_out, pg_const, 4096u) == 0);

    /* WKdm-P3 v2 round-trip bit-exactness on sparse game_state + float32 vertex slab (grows 1 slab page) */
    memset(pg_game, 0, sizeof(pg_game));
    for (uint32_t i = 0u; i < 1024u; i += 64u) {
        ((uint32_t *)pg_game)[i]     = 0x803A6000u + (i & 0xFFu);
        ((uint32_t *)pg_game)[i + 1] = 0x3F800000u;
        ((uint32_t *)pg_game)[i + 2] = 0x3F800000u;
        ((uint32_t *)pg_game)[i + 3] = 0xFFFFFFFFu;
    }
    for (uint32_t i = 0u; i < 1024u; ++i) {
        ((uint32_t *)pg_vtx)[i] = ((i & 7u) < 4u) ? 0x3F800000u : (0x40400000u + (i & 0x1FFu));
    }
    assert(oxos_zram_store(z, 3u, pg_game) == 1);
    assert(oxos_zram_store(z, 4u, pg_vtx) == 1);
    assert(oxos_zram_load(z, 3u, pg_out) && memcmp(pg_out, pg_game, 4096u) == 0);
    assert(oxos_zram_load(z, 4u, pg_out) && memcmp(pg_out, pg_vtx, 4096u) == 0);
    ops->zram_stats(&zs);
    assert(zs.zram_phys_kb > 0u && zs.effective_ratio_x100 >= 200u && zs.decomp_faults_s >= 2u);

    /* Incompressible PRNG page (> 3072 B): rejected when mem_press == 0 (0 B wasted), written to Z: when mem_press >= 1 */
    uint32_t x = 0x12345678u;
    for (uint32_t i = 0u; i < 1024u; ++i) { x ^= x << 13; x ^= x >> 17; x ^= x << 5; ((uint32_t *)pg_rand)[i] = x; }
    z->mem_press = 0u;
    assert(oxos_zram_store(z, 5u, pg_rand) == 0 && z->incomp_rejects == 1u);
    z->mem_press = 1u;
    assert(oxos_zram_store(z, 5u, pg_rand) == 1 && z->incomp_rejects == 2u && z->z_writeback_kb >= 4u);
    assert(oxos_zram_load(z, 5u, pg_out) && memcmp(pg_out, pg_rand, 4096u) == 0);

    /* Closed-loop CPU-budget cap shrink triggers cold-tail Z: writeback + non-aliasing slab free */
    uint32_t phys_before = z->phys_pages;
    oxos_zram_eval_cap(z, 500u, 200u); /* decomp_us_frame 500 > budget 200 -> shrink & spill */
    assert(z->zswap_spills >= 1u && z->phys_pages <= phys_before);
    assert(oxos_zram_load(z, 3u, pg_out) && memcmp(pg_out, pg_game, 4096u) == 0);

    /* Drop all pages -> zsmalloc deflates cleanly all the way back to 0 B! */
    for (uint32_t k = 1u; k <= 5u; ++k) oxos_zram_drop(z, k);
    assert(z->phys_pages == 0u && g_zram_live_pages == 0u);
    free(z);

    /* 7. Bounded idle KSM (<= 4 pages/frame, <= 80 us/frame, skips DMA/WC) */
    oxos_ksm_ctx_t ksm;
    uint32_t ksm_freed = 0u;
    oxos_ksm_init(&ksm, 999u, ksm_on_free, ksm_on_remap, &ksm_freed);
    uint8_t d1[4096], d2[4096], dma[4096] = {0};
    memset(d1, 0x77, 4096u); memset(d2, 0x77, 4096u);
    oxos_ksm_register(&ksm, 1u, 10u, pg_zero, 1u, 0u);
    oxos_ksm_register(&ksm, 2u, 11u, d1, 1u, 0u);
    oxos_ksm_register(&ksm, 3u, 12u, d2, 1u, 0u);
    oxos_ksm_register(&ksm, 4u, 13u, dma, 1u, 1u);
    assert(oxos_ksm_idle_step(&ksm, 80u) == 2u && ksm.zero_merges == 1u && ksm.dup_merges == 1u && !ksm.ents[3].merged);

    /* 8. Real src/memory.c branchless bridge + closed-loop 64MB SIM sim_pg pressure trigger */
    mm_bridge_attach(NULL); /* noop fallback */
    assert(mem_shrink_sync_v2(4096u, OXOS_MM_SCORE_UNLIM) == 0u && mem_unaccounted_v2() == 0u);
    mm_bridge_attach(ops);  /* real OXOS MM v2 engine */
    assert(mem_unaccounted_v2() == 0u);

    assert(mem_sim64_pressure_pg(65536u) == 0u);
    assert(mem_sim64_pressure_pg(70000u) == 0u);
    assert(mem_sim64_pressure_pg(61440u) == 1024u); /* 4 MiB headroom */
    assert(mem_sim64_pressure_pg(63488u) == 512u);  /* 2 MiB headroom */

    /* Verify Ring-0 OXOS MM v2 direct reclaim helper still responds to explicit deficit */
    uint32_t sim_pg = mem_sim64_pressure_pg(63488u);
    assert(sim_pg == 512u);
    uint32_t deficit = 1024u - sim_pg;
    uint32_t reclaimed = mem_shrink_sync_v2(deficit << 12, OXOS_MM_SCORE_UNLIM);
    assert(reclaimed >= (deficit << 12));

    printf("PASS mm_v2_all (limit=%u MiB, zram_0B_deflate=ok, sim64_reclaim=%u KiB)\n",
           oxos_mm_v2_mem_limit_bytes() >> 20, reclaimed >> 10);
    return 0;
}
`

func TestOXOSMMv2FullSuite(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	drv := filepath.Join(dir, "mm_v2_driver.c")
	bin := filepath.Join(dir, "mm_v2_driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(drv, []byte(mmV2DriverC), 0644); err != nil {
		t.Fatal(err)
	}
	mmDir, _ := filepath.Abs(filepath.Join("..", "..", "oxos", "kernel", "modules", "mm_v2"))
	srcDir, _ := filepath.Abs(filepath.Join("..", "..", "src"))
	cc := exec.Command(gcc,
		"-O2", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror",
		"-I"+mmDir, "-I"+srcDir,
		filepath.Join(mmDir, "oxos_mm_v2_core.c"),
		drv, "-o", bin,
	)
	if out, err := cc.CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	out, err := exec.Command(bin).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "PASS mm_v2_all") {
		t.Fatalf("mm_v2_driver failed (%v):\n%s", err, out)
	}
}

const mmV2ZeroNeedDriverC = `
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define H7_MM_HOSTTEST 1
#include "oxos_mm_v2.h"
#include "oxos_mm_v2_core.c"

typedef struct { uint32_t granted, grows; } zneed_cli_t;
static uint32_t zneed_grow(void *base, uint32_t new_b, void *ctx) {
    (void)base;
    zneed_cli_t *c = (zneed_cli_t *)ctx;
    c->granted = new_b;
    c->grows++;
    return new_b;
}

int main(void) {
    static uint8_t tlsf_pool[64u << 10];
    const oxos_mm_v2_api_t *api = oxos_mm_v2_ops();
    assert(api != NULL);
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), 128u << 20);

    zneed_cli_t cli = {0u, 0u};
    oxos_mm_contract_t c;
    memset(&c, 0, sizeof(c));
    c.cls = (uint8_t)MM_CLS_ELASTIC;
    c.parent_feat = (uint8_t)MM_FEAT_CULLER;
    c.floor_b = 0u;
    c.ceil_b = 4u << 20;
    c.step_b = 4096u;
    c.live_need = NULL;
    c.grow = zneed_grow;
    c.ctx = &cli;

    uint32_t h = 0u;
    assert(api->bind(&h, &c, 0u) == 1u && h != 0u);
    assert(mm_inflate_free() == 0u);
    assert(g_slots[h - 1u].granted_b == 0u && cli.grows == 0u);

    uint32_t want = 256u << 10;
    assert(api->need(h, want) == want);
    assert(mm_inflate_free() == 0u);
    assert(g_slots[h - 1u].granted_b == want);

    uint32_t g0 = cli.grows;
    assert(api->need(h, want) == want && cli.grows == g0);

    api->unbind(h);
    puts("PASS TestMmInflateRespectsZeroLiveNeed");
    return 0;
}
`

func TestMmInflateRespectsZeroLiveNeed(t *testing.T) {
	root := filepath.Join("..", "..")
	tmp := t.TempDir()
	src := filepath.Join(tmp, "zneed_test.c")
	bin := filepath.Join(tmp, "zneed_test")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(src, []byte(mmV2ZeroNeedDriverC), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join(root, "oxos", "kernel", "modules", "mm_v2")
	cmd := exec.Command("gcc", "-O2", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", "-I", inc, src, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil || !strings.Contains(string(out), "PASS") {
		t.Fatalf("test failed: %v\n%s", err, out)
	}
}

const mmV2StepRollbackDriverC = `
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "oxos_mm_v2_core.c"

typedef struct { uint32_t granted, grows, cap_b; } p168_cli_t;
static uint32_t p168_grow(void *base, uint32_t new_b, void *ctx) {
    (void)base;
    p168_cli_t *c = (p168_cli_t *)ctx;
    c->grows++;
    uint32_t got = new_b <= c->cap_b ? new_b : c->cap_b;
    if (got > c->granted) c->granted = got;
    return c->granted;
}

int main(void) {
    static uint8_t tlsf_pool[64u << 10];
    const oxos_mm_v2_api_t *api = oxos_mm_v2_ops();
    assert(api != NULL);
    oxos_mm_v2_init(tlsf_pool, sizeof(tlsf_pool), (128u << 10) + OXOS_MM_RESERVE_MAX);

    /* Pin 32 KiB so avail == 32 KiB (< 64 KiB step_b of high-prio client A). */
    oxos_mm_contract_t cpin;
    memset(&cpin, 0, sizeof(cpin));
    cpin.cls = (uint8_t)MM_CLS_PINNED_DMA;
    cpin.floor_b = 32u << 10; cpin.ceil_b = 32u << 10;
    uint32_t hpin = 0u;
    assert(api->bind(&hpin, &cpin, 32u << 10) == 1u);

    /* 1. step_b > avail starvation: higher-rated A (step=64K) must not starve B (step=0). */
    p168_cli_t cliA = {0u, 0u, 128u << 10}, cliB = {0u, 0u, 128u << 10};
    oxos_mm_contract_t cA = {0}, cB = {0};
    cA.cls = (uint8_t)MM_CLS_ELASTIC; cA.parent_feat = (uint8_t)MM_FEAT_GEAA;   cA.ceil_b = 128u << 10; cA.step_b = 64u << 10; cA.grow = p168_grow; cA.ctx = &cliA;
    cB.cls = (uint8_t)MM_CLS_ELASTIC; cB.parent_feat = (uint8_t)MM_FEAT_CULLER; cB.ceil_b = 128u << 10; cB.step_b = 0u;        cB.grow = p168_grow; cB.ctx = &cliB;
    uint32_t hA = 0u, hB = 0u;
    assert(api->bind(&hA, &cA, 0u) == 1u && api->bind(&hB, &cB, 0u) == 1u);
    g_slots[hA - 1u].live_need_b = 64u << 10;
    g_slots[hB - 1u].live_need_b = 32u << 10;
    assert(mm_inflate_free() == (32u << 10));
    assert(cliA.granted == 0u && g_slots[hA - 1u].granted_b == 0u);
    assert(cliB.granted == (32u << 10) && g_slots[hB - 1u].granted_b == (32u << 10));
    assert(g_free_b == OXOS_MM_RESERVE_MAX);
    api->unbind(hA); api->unbind(hB); api->unbind(hpin);

    /* 2. grow() OOM (0 B) and partial-grant (8 KiB of 32 KiB) rollback in mm_need & mm_inflate_free. */
    p168_cli_t cliC = {0u, 0u, 0u};
    oxos_mm_contract_t cC = {0};
    cC.cls = (uint8_t)MM_CLS_ELASTIC; cC.parent_feat = (uint8_t)MM_FEAT_CULLER; cC.ceil_b = 64u << 10; cC.grow = p168_grow; cC.ctx = &cliC;
    uint32_t hC = 0u;
    assert(api->bind(&hC, &cC, 0u) == 1u);
    uint32_t free0 = g_free_b;
    assert(api->need(hC, 32u << 10) == 0u && g_slots[hC - 1u].granted_b == 0u && g_free_b == free0);
    assert(mm_inflate_free() == 0u && g_free_b == free0);
    cliC.cap_b = 8u << 10;
    assert(mm_inflate_free() == (8u << 10));
    assert(g_slots[hC - 1u].granted_b == (8u << 10) && g_free_b == free0 - (8u << 10));
    cliC.cap_b = 12u << 10;
    assert(api->need(hC, 32u << 10) == (12u << 10));
    assert(g_slots[hC - 1u].granted_b == (12u << 10) && g_free_b == free0 - (12u << 10));
    api->unbind(hC);
    puts("PASS TestMmV2StepStarvationAndGrowRollback");
    return 0;
}
`

func TestMmV2StepStarvationAndGrowRollback(t *testing.T) {
	root := filepath.Join("..", "..")
	tmp := t.TempDir()
	src, bin := filepath.Join(tmp, "p168_test.c"), filepath.Join(tmp, "p168_test")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(src, []byte(mmV2StepRollbackDriverC), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join(root, "oxos", "kernel", "modules", "mm_v2")
	if out, err := exec.Command("gcc", "-O2", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", "-I", inc, src, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil || !strings.Contains(string(out), "PASS") {
		t.Fatalf("test failed: %v\n%s", err, out)
	}
}
