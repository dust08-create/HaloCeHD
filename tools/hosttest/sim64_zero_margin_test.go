package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1472: Production-code hosttest suite compiling real src/memory.c, src/dev/dv_mem.c,
// src/fb_pool.c (fb_pool_mode_bytes), and src/pf_ov.c (ov_put_signed_mb1 / ov_hex16) to prove:
//  1. Zero-margin release reclaim before refuse (0 dead reserve, Z_LRU evicted first, retry succeeds).
//  2. Level-triggered 100-frame continuous 64MB SIM pressure (kills 4-of-32-frame bug).
//  3. Real mem_sl[] shrink (pbj_h_pool / tick_h_tbl / seam_cpu) under 64MB SIM.
//  4. Non-fatal emergency spill & clean recovery (exact g_sim64_spill_b, offending cid, negative FREE).
//  5. Strict 10 MiB dev arena isolation (9.5 MiB dv_pool_alloc -> 0 KiB change in rel_used_kb, DEV 9.5/10.0MB).
//  6. Exact negative FREE formatting (-13.5/64MB, -0.1 edge case, +12.4/128MB).
//  7. Zero-slack fb_pool native 720P vs 480P WIDE (~4.44 MiB reclaimed in 720P; hybrid temp ONLY in 480P WIDE).
func TestSim64ZeroMarginSuite(t *testing.T) {
	fbBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "fb_pool.c"))
	if err != nil {
		t.Fatal(err)
	}
	fbSrc := string(fbBytes)
	const fbBeg, fbEnd = "/* FB_POOL_SIZE_BEGIN", "/* FB_POOL_SIZE_END */"
	f0, f1 := strings.Index(fbSrc, fbBeg), strings.Index(fbSrc, fbEnd)
	if f0 < 0 || f1 <= f0 {
		t.Fatal("FB_POOL_SIZE_BEGIN..END markers not found in src/fb_pool.c")
	}
	fbBlock := fbSrc[f0 : f1+len(fbEnd)]

	ovBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "pf_ov.c"))
	if err != nil {
		t.Fatal(err)
	}
	ovSrc := string(ovBytes)
	const ovBeg, ovEnd = "/* OV_FREE_FMT_BEGIN", "/* OV_FREE_FMT_END */"
	o0, o1 := strings.Index(ovSrc, ovBeg), strings.Index(ovSrc, ovEnd)
	if o0 < 0 || o1 <= o0 {
		t.Fatal("OV_FREE_FMT_BEGIN..END markers not found in src/pf_ov.c")
	}
	ovBlock := ovSrc[o0 : o1+len(ovEnd)]

	driver := fmt.Sprintf(`
#define H7_MM_HOSTTEST            1
#define H7_MEMORY_HOSTTEST        1
#define H7_MEMORY_HOSTTEST_CUSTOM 1
#define H7_MEMORY_HOSTTEST_SIM64  1
#define H7_DV_MEM_HOSTTEST        1
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "memory.h"

typedef uint32_t u32;
typedef int32_t  s32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define H7_TYPES_DEFINED 1

/* ---- Simulated Xbox physical RAM (128 MiB or 64 MiB) + mock kernel contiguous allocator ---- */
static u32 sim_tot_pg = 32768u;   /* 128 MiB = 32768 * 4 KiB */
static u32 sim_avail_pg = 32768u;
static u32 sim_kalloc_fail_cnt, sim_krnl_queries;
static u32 sim_sound_last_pg = 0xFFFFFFFFu, sim_tex_last_pg = 0xFFFFFFFFu;
u8 set_sim64 = 0u;

typedef struct {
    u32 va;
    u32 size;
    u8 used;
} sim_kblk_t;
#define SIM_MAX_KBLK 64u
static sim_kblk_t sim_kblks[SIM_MAX_KBLK];
static u32 sim_va_bump_lo = 0x82000000u; /* < 64 MiB physical (0x02000000) */
static u32 sim_va_bump_hi = 0x84000000u; /* >= 64 MiB physical (0x04000000) */

static u32 sim_kalloc_raw(u32 sz, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 pg = (sz + 0xFFFu) >> 12, i;
    (void)align; (void)prot; (void)hi;
    if (pg > sim_avail_pg) { sim_kalloc_fail_cnt++; return 0u; }
    for (i = 0u; i < SIM_MAX_KBLK; i++) {
        if (!sim_kblks[i].used) {
            u32 va;
            if (lo >= 0x04000000u) {
                va = sim_va_bump_hi;
                sim_va_bump_hi += (pg << 12);
            } else {
                va = sim_va_bump_lo;
                sim_va_bump_lo += (pg << 12);
            }
            sim_kblks[i].va = va;
            sim_kblks[i].size = pg << 12;
            sim_kblks[i].used = 1u;
            sim_avail_pg -= pg;
            return va;
        }
    }
    return 0u;
}

static void sim_kfree_raw(u32 va)
{
    u32 i;
    for (i = 0u; i < SIM_MAX_KBLK; i++) {
        if (sim_kblks[i].used && sim_kblks[i].va == va) {
            sim_avail_pg += sim_kblks[i].size >> 12;
            memset(&sim_kblks[i], 0, sizeof sim_kblks[i]);
            return;
        }
    }
}

static u32 sim_dv_arena_reserved;

static u32 dv_host_kmem(u32 pool, u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 pg = (n + 0xFFFu) >> 12;
    (void)lo; (void)hi; (void)align; (void)prot;
    if (!pool && n == (10u << 20) && !sim_dv_arena_reserved) {
        if (pg > sim_avail_pg) return 0u;
        sim_avail_pg -= pg;
        sim_dv_arena_reserved = 1u;
        /* Return real host pointer cast to u32? Use uintptr_t in 64-bit host via dedicated helper! */
        return 1u; /* handled via dv_arena_setup below */
    }
    return 0u;
}
static void dv_host_kfree(u32 pool, u32 va) { (void)pool; (void)va; }

static u32 mem_krnl_query(u32 *tot_pg, u32 *avail_pg)
{
    sim_krnl_queries++;
    *tot_pg = sim_tot_pg;
    *avail_pg = sim_avail_pg;
    return 1u;
}

#define MEM_KALLOC(sz, lo, hi, al, pr) sim_kalloc_raw((sz), (lo), (hi), (al), (pr))
#define MEM_KFREE(va)                  sim_kfree_raw((va))

static mem_stats_t host_ga_stats;
const mem_stats_t *gpu_arena_stat_current(void) { return &host_ga_stats; }
static u32 mem_vis_ready(u16 slot) { (void)slot; return 1u; }
static void mem_copy_reloc(u32 dst, u32 src, u32 bytes) { (void)dst; (void)src; (void)bytes; }
void mem_sound_tick(u32 avail_pg) { sim_sound_last_pg = avail_pg; }
void mem_tex_tick(u32 avail_pg)   { sim_tex_last_pg = avail_pg; }
void seam_mm_map_end(void) {}
void seam_mm_idle_tick(void) {}

/* Include real production src/memory.c */
#include "memory.c"

/* Include real production src/dev/dv_mem.c (with 64-bit-host-safe arena init wrapper) */
static u8 sim_dv_buf_64[(10u << 20) + 4096u];
static uintptr_t sim_dv_base_ptr;
#undef DV_CAP
#define DV_CAP (10u << 20)
#include "dev/dv_mem.c"

static void sim_reset_all(u32 ram_mb, u32 stock_used_mb)
{
    u32 i;
    for (i = 0u; i < SIM_MAX_KBLK; i++) {
        if (sim_kblks[i].used) { memset(&sim_kblks[i], 0, sizeof sim_kblks[i]); }
    }
    memset(mem_ch, 0, sizeof mem_ch);
    memset(mem_sp, 0, sizeof mem_sp);
    memset(mem_sl, 0, sizeof mem_sl);
    memset(mem_el, 0, sizeof mem_el);
    memset(mem_ret, 0, sizeof mem_ret);
    memset(mem_sl_spill, 0, sizeof mem_sl_spill);
    memset(mem_ch_flags, 0, sizeof mem_ch_flags);
    memset(&mem_st_own, 0, sizeof mem_st_own);
    memset(&mem_st_comb, 0, sizeof mem_st_comb);
    memset(&host_ga_stats, 0, sizeof host_ga_stats);
    mem_next_id = 1u; mem_frame_seq = 0u; mem_swept = 0u;
    mem_frame_chunk = 0xFFu; mem_low_wb_chunk = 0xFFu; mem_press_latch = 0u; mem_frame_live = 0u;
    mem_free_now = 0u; mem_free_win_min = 0u;
    g_ram_mb = ram_mb; g_ram64 = (ram_mb <= 64u) ? 1u : 0u;
    set_sim64 = 0u;
    g_sim64_rel_used_b = 0u; g_sim64_spill_b = 0u; g_sim64_spill_peak_b = 0u;
    g_sim64_last_oom_cid = 0u; g_sim64_oom_hit = 0u; g_sim64_at_cap = 0u;
    g_sim64_raw_kb = 0u; g_sim64_dv_kb = 0u; g_sim64_est_rel_kb = 0u; g_sim64_peak_kb = 0u;
    g_sim64_fb_spill_b = 0u; g_sim64_reclaim_calls = 0u; mem_sim64_reclaim_cool = 0u;
    sim_krnl_queries = 0u;
    dv_mem = 0u; dv_img = 0u; dv_refused = 0u;
    g_dv_arena_base = 0u; g_dv_arena_cap_b = 0u; g_dv_arena_used_b = 0u; g_dv_arena_peak_b = 0u; g_dv_ext_used_b = 0u;
    g_dv_arena_tried = 1u; /* host initializes 64-bit-safe arena pointer below */
    g_dv_free_head = 0;
    sim_dv_arena_reserved = 0u;
    sim_va_bump_lo = 0x82000000u;
    sim_va_bump_hi = 0x84000000u;
    sim_tot_pg = ram_mb << 8;
    sim_avail_pg = (ram_mb - stock_used_mb) << 8;
    sim_kalloc_fail_cnt = 0u;
}

static void sim_init_dev_arena_64(void)
{
    if (g_ram64) { g_dv_arena_cap_b = 0u; g_dv_arena_base = 0u; return; }
    sim_dv_base_ptr = ((uintptr_t)sim_dv_buf_64 + 4095u) & ~(uintptr_t)4095u;
    sim_avail_pg -= ((10u << 20) >> 12);
    dv_arena_setup(sim_dv_base_ptr, 10u << 20);
}

/* ---- Include real production ov_put_signed_mb1 / ov_hex16 from src/pf_ov.c ---- */
static u16 *ov_dec(u16 *d, u32 v)
{
    char b[10]; u32 n = 0;
    do { b[n++] = (char)('0' + v %% 10u); v /= 10u; } while (v);
    while (n) *d++ = (u16)b[--n];
    return d;
}
%s

static void fmt_signed_str(char *out, s32 kb)
{
    u16 w[32], *e = ov_put_signed_mb1(w, kb);
    u32 n = (u32)(e - w), i;
    for (i = 0u; i < n; i++) out[i] = (char)w[i];
    out[n] = 0;
}

/* ---- Include real production fb_pool_mode_bytes from src/fb_pool.c ---- */
%s

static int fails;
static void chk(const char *name, int cond)
{
    if (!cond) { printf("FAIL %%s\n", name); fails++; }
}

static u32 tick_rebind_cnt, tick_last_b, zlru_rebind_cnt, zlru_last_b, norm_rebind_cnt, norm_last_b;
static void tick_rebind_cb(void *b, uint32_t g, void *ctx) { (void)b; (void)ctx; tick_rebind_cnt++; tick_last_b = g; }
static void zlru_rebind_cb(void *b, uint32_t g, void *ctx) { (void)b; (void)ctx; zlru_rebind_cnt++; zlru_last_b = g; }
static void norm_rebind_cb(void *b, uint32_t g, void *ctx) { (void)b; (void)ctx; norm_rebind_cnt++; norm_last_b = g; }

static mem_client_desc_t make_ioc_desc(u16 cid, u32 min_b, u32 tgt_b, u32 max_b, u16 flags, u8 zone, u8 feat, mem_rebind_fn cb)
{
    mem_client_desc_t d;
    memset(&d, 0, sizeof d);
    d.contract.req.owner_id = cid;
    d.contract.req.align = 64u;
    d.contract.req.min_bytes = min_b;
    d.contract.req.target_bytes = tgt_b;
    d.contract.req.max_bytes = max_b;
    d.contract.req.flags = flags;
    d.contract.req.lifetime = (u8)MEM_LIFE_MAP;
    d.contract.req.mem_class = (u8)(zone == MEM_ZONE_LOW_DMA ? MEM_CLASS_GPU_CONTIG : MEM_CLASS_CPU);
    d.contract.req.oom_policy = (u8)MEM_OOM_DEGRADE;
    d.contract.profile = (u8)MEM_PROFILE_CONTINUOUS;
    d.contract.zone = zone;
    d.elem_bytes = 1u;
    d.on_rebind = cb;
    d.client_id = cid;
    d.pf_stage = 1u;
    d.parent_feat = feat;
    return d;
}

int main(void)
{
    /* =====================================================================
     * TEST 1: Zero-Margin Release Reclaim Before Refuse (0 dead reserve, Z_LRU evicted first)
     * ===================================================================== */
    sim_reset_all(64u, 60u); /* Physical 64 MiB console with only 4 MiB free (0 dead reserve!) */
    mem_arena_sweep();
    chk("t1_zero_reserve_swept_all_4mb", mem_st_own.capacity_bytes == (4u << 20));
    chk("t1_avail_pg_zero", sim_avail_pg == 0u);
    {
        mem_handle_t h_zlru = {0}, h_norm = {0}, h_big = {0};
        /* Bind two equal-score elastic clients filling all 4 MiB: one Z_LRU, one RAM-only */
        mem_client_desc_t d_zlru = make_ioc_desc(0xC104u, 256u << 10, 2u << 20, 2u << 20, MEM_FLAG_BACK_Z_LRU, MEM_ZONE_GENERAL, (u8)MM_FEAT_CULLER, zlru_rebind_cb);
        mem_client_desc_t d_norm = make_ioc_desc(0xC105u, 256u << 10, 1536u << 10, 1536u << 10, 0u, MEM_ZONE_GENERAL, (u8)MM_FEAT_CULLER, norm_rebind_cb);
        mem_contract_t c_fixed;
        chk("t1_bind_zlru", mem_bind_client(&h_zlru, &d_zlru) == MEM_ST_GRANTED);
        chk("t1_bind_norm", mem_bind_client(&h_norm, &d_norm) == MEM_ST_GRANTED);
        /* Arena is now at 3.5/4.0 MiB (only 512 KiB free, 0 kernel pages). Request 1.5 MiB FIXED:
         * MUST synchronously reclaim Z_LRU victim FIRST before touching RAM-only victim, then succeed! */
        memset(&c_fixed, 0, sizeof c_fixed);
        c_fixed.req.owner_id = 0xF001u; c_fixed.req.align = 64u;
        c_fixed.req.min_bytes = 1536u << 10; c_fixed.req.target_bytes = 1536u << 10; c_fixed.req.max_bytes = 1536u << 10;
        c_fixed.req.lifetime = (u8)MEM_LIFE_MAP; c_fixed.req.mem_class = (u8)MEM_CLASS_CPU;
        c_fixed.req.oom_policy = (u8)MEM_OOM_REFUSE;
        c_fixed.profile = (u8)MEM_PROFILE_FIXED; c_fixed.zone = (u8)MEM_ZONE_GENERAL;
        chk("t1_reclaim_before_refuse", mem_acquire(&c_fixed, &h_big) == MEM_ST_GRANTED);
        chk("t1_zlru_evicted_first", h_zlru.granted_bytes < (2u << 20) && zlru_last_b == h_zlru.granted_bytes);
        chk("t1_norm_spared", h_norm.granted_bytes == (1536u << 10));
        mem_release(&h_big); mem_release(&h_norm); mem_release(&h_zlru);
    }

    /* =====================================================================
     * TEST 2: Level-Triggered 100-Frame Continuous 64MB SIM Pressure + Real mem_sl[] Shrink
     * ===================================================================== */
    sim_reset_all(128u, 58u); /* 128 MiB devkit: 58 MiB stock/fb_pool + 10 MiB dev arena */
    sim_init_dev_arena_64();
    mem_swept = 1u; /* manual controlled chunks for deterministic 64 MiB boundary test */
    set_sim64 = 1u;
    {
        /* Bind real mem_sl[] elastic clients: tick_h_tbl (IoC CPU), pbj_h_pool (LOW_DMA fence-defer), seam_cpu (manual-ack) */
        mem_handle_t h_tick = {0}, h_pbj = {0}, h_seam = {0}, h_pin = {0};
        mem_client_desc_t d_tick = make_ioc_desc(0xC201u, 0u, 1024u << 10, 1024u << 10, 0u, MEM_ZONE_GENERAL, (u8)MM_FEAT_TICK, tick_rebind_cb);
        mem_client_desc_t d_pbj  = make_ioc_desc(0xC108u, 512u << 10, 1024u << 10, 1536u << 10, MEM_FLAG_FENCE_DEFER, MEM_ZONE_LOW_DMA, (u8)MM_FEAT_CULLER, 0);
        mem_contract_t c_seam, c_pin;
        u32 f, press_hits = 0u;
        chk("t2_bind_tick", mem_bind_client(&h_tick, &d_tick) == MEM_ST_GRANTED);
        chk("t2_bind_pbj",  mem_bind_client(&h_pbj, &d_pbj) == MEM_ST_GRANTED);
        memset(&c_seam, 0, sizeof c_seam);
        c_seam.req.owner_id = 0x5E01u; c_seam.req.align = 64u;
        c_seam.req.min_bytes = 0u; c_seam.req.target_bytes = 1024u << 10; c_seam.req.max_bytes = 2048u << 10;
        c_seam.req.flags = MEM_FLAG_BACK_Z_LRU;
        c_seam.req.lifetime = (u8)MEM_LIFE_MAP; c_seam.req.mem_class = (u8)MEM_CLASS_CPU;
        c_seam.req.oom_policy = (u8)MEM_OOM_DEGRADE;
        c_seam.profile = (u8)MEM_PROFILE_CONTINUOUS; c_seam.zone = (u8)MEM_ZONE_GENERAL;
        chk("t2_acq_seam", mem_acquire(&c_seam, &h_seam) == MEM_ST_GRANTED);
        chk("t2_bind_seam", mem_elastic_bind(&h_seam, 0x5E01u, 1u, (u8)MM_FEAT_GEAA) == 1u);
        /* Pin 3 MiB FIXED -> total retail = 58 + 1 + 1 + 1 + 3 = 64.0 MiB (exact cap!) */
        memset(&c_pin, 0, sizeof c_pin);
        c_pin.req.owner_id = 0xF002u; c_pin.req.align = 64u;
        c_pin.req.min_bytes = 3u << 20; c_pin.req.target_bytes = 3u << 20; c_pin.req.max_bytes = 3u << 20;
        c_pin.req.lifetime = (u8)MEM_LIFE_MAP; c_pin.req.mem_class = (u8)MEM_CLASS_CPU;
        c_pin.req.oom_policy = (u8)MEM_OOM_REFUSE;
        c_pin.profile = (u8)MEM_PROFILE_FIXED; c_pin.zone = (u8)MEM_ZONE_GENERAL;
        chk("t2_acq_pin", mem_acquire(&c_pin, &h_pin) == MEM_ST_GRANTED);
        /* Trigger 1 frame tick at 64.0 MiB -> real mem_sl[] IoC client (tick_h_tbl) shrinks synchronously! */
        mem_frame_tick();
        chk("t2_tick_shrunk_sync", h_tick.granted_bytes == 0u && tick_last_b == 0u);
        /* Hold retail pinned at 64.0 MiB across 100 consecutive frames -> level-triggered 100/100 + seam/pbj armed! */
        {
            mem_handle_t h_hold = {0};
            c_pin.req.min_bytes = 1u << 20; c_pin.req.target_bytes = 1u << 20; c_pin.req.max_bytes = 1u << 20;
            chk("t2_acq_hold", mem_acquire(&c_pin, &h_hold) == MEM_ST_GRANTED);
            for (f = 0u; f < 100u; f++) {
                mem_frame_tick();
                if (mem_pressure_active()) press_hits++;
            }
            chk("t2_100_of_100_continuous_pressure", press_hits == 100u);
            chk("t2_seam_armed_shrink", mem_pending_shrink(&h_seam) != 0u);
            chk("t2_pbj_armed_shrink", mem_pending_shrink(&h_pbj) != 0u);
            mem_release(&h_hold);
        }
        mem_release(&h_pin); mem_release(&h_seam); mem_release(&h_pbj); mem_release(&h_tick);
    }

    /* =====================================================================
     * TEST 3: Non-Fatal Emergency Spill (+13.5 MiB past 64 MiB), Offender CID, Negative FREE, & Clean Recovery
     * ===================================================================== */
    sim_reset_all(128u, 60u); /* 60 MiB stock/fb_pool + 10 MiB dev arena */
    sim_init_dev_arena_64();
    mem_swept = 1u;
    set_sim64 = 1u;
    {
        mem_handle_t h_base = {0}, h_sp[5];
        mem_contract_t c;
        char fbuf[32];
        u32 k, rel_kb;
        s32 free_kb;
        memset(h_sp, 0, sizeof h_sp);
        memset(&c, 0, sizeof c);
        c.req.owner_id = 0xAA01u; c.req.align = 64u;
        c.req.min_bytes = 4u << 20; c.req.target_bytes = 4u << 20; c.req.max_bytes = 4u << 20;
        c.req.lifetime = (u8)MEM_LIFE_MAP; c.req.mem_class = (u8)MEM_CLASS_CPU;
        c.req.oom_policy = (u8)MEM_OOM_REFUSE;
        c.profile = (u8)MEM_PROFILE_FIXED; c.zone = (u8)MEM_ZONE_GENERAL;
        /* Reach exact 64.0 MiB (0 spill) */
        chk("t3_base_4mb", mem_acquire(&c, &h_base) == MEM_ST_GRANTED);
        chk("t3_zero_spill_at_64mb", g_sim64_spill_b == 0u);
        /* Exceed 64 MiB by exact 13.5 MiB (3 x 4 MiB + 1.5 MiB) under offender cid 0xC108 */
        c.req.owner_id = 0xC108u;
        for (k = 0u; k < 3u; k++) {
            c.req.min_bytes = c.req.target_bytes = c.req.max_bytes = 4u << 20;
            chk("t3_spill_4mb_nonfatal", mem_acquire(&c, &h_sp[k]) == MEM_ST_GRANTED);
        }
        c.req.min_bytes = c.req.target_bytes = c.req.max_bytes = 1536u << 10; /* 1.5 MiB */
        chk("t3_spill_1p5mb_nonfatal", mem_acquire(&c, &h_sp[3]) == MEM_ST_GRANTED);
        chk("t3_spill_exact_13p5mb", g_sim64_spill_b == (13824u << 10));
        chk("t3_spill_cid_exact", g_sim64_last_oom_cid == 0xC108u);
        chk("t3_oom_alert_armed", g_sim64_oom_hit >= 4u);
        rel_kb = mem_sim64_rel_used_kb(sim_tot_pg, sim_avail_pg);
        free_kb = 65536 - (s32)rel_kb;
        chk("t3_free_kb_neg_13p5mb", free_kb == -13824);
        fmt_signed_str(fbuf, free_kb);
        chk("t3_fmt_neg_13p5", strcmp(fbuf, "-13.5") == 0);
        /* Verify negative edge cases (-1 KiB -> -0.1, never -0.0; -1023 KiB -> -1.0; +12698 KiB -> 12.4) */
        fmt_signed_str(fbuf, -1);     chk("t3_fmt_neg_1kb", strcmp(fbuf, "-0.1") == 0);
        fmt_signed_str(fbuf, -1023);  chk("t3_fmt_neg_1023kb", strcmp(fbuf, "-1.0") == 0);
        fmt_signed_str(fbuf, 12698);  chk("t3_fmt_pos_12p4", strcmp(fbuf, "12.4") == 0);
        /* Recover: release spilled allocations -> spill returns to 0, FREE becomes positive */
        for (k = 0u; k < 4u; k++) mem_release(&h_sp[k]);
        mem_release(&h_base);
        chk("t3_spill_recovered_zero", g_sim64_spill_b == 0u);
        chk("t3_at_cap_cleared", g_sim64_at_cap == 0u);
        rel_kb = mem_sim64_rel_used_kb(sim_tot_pg, sim_avail_pg);
        free_kb = 65536 - (s32)rel_kb;
        chk("t3_free_positive_again", free_kb == 4096);
    }

    /* =====================================================================
     * TEST 4: Strict 10 MiB Dev Arena Isolation (9.5 MiB dv_pool_alloc -> 0 KiB impact on rel_used_kb)
     * ===================================================================== */
    sim_reset_all(128u, 52u);
    sim_init_dev_arena_64();
    mem_swept = 1u;
    set_sim64 = 1u;
    {
        u32 rel_before = mem_sim64_rel_used_kb(sim_tot_pg, sim_avail_pg);
        void *p95 = dv_pool_alloc(9728u << 10); /* exact 9.5 MiB */
        u32 rel_after = mem_sim64_rel_used_kb(sim_tot_pg, sim_avail_pg);
        char dv_u[16], dv_c[16];
        chk("t4_dv_9p5mb_ok", p95 != 0);
        chk("t4_zero_impact_on_rel_used_kb", rel_after == rel_before);
        chk("t4_dv_used_exact", g_dv_arena_used_b == (9728u << 10));
        chk("t4_dv_cap_10mb", g_dv_arena_cap_b == (10u << 20));
        fmt_signed_str(dv_u, (s32)(g_dv_arena_used_b >> 10));
        fmt_signed_str(dv_c, (s32)(g_dv_arena_cap_b >> 10));
        chk("t4_dev_fmt_9p5_of_10p0", strcmp(dv_u, "9.5") == 0 && strcmp(dv_c, "10.0") == 0);
        /* Exceeding 10 MiB dev arena MUST refuse (never spill into release RAM!) */
        chk("t4_dv_over_10mb_refused", dv_pool_alloc(1u << 20) == 0 && dv_refused >= 1u);
        chk("t4_still_zero_impact_on_rel", mem_sim64_rel_used_kb(sim_tot_pg, sim_avail_pg) == rel_before);
        dv_pool_free(p95, 9728u << 10);
        chk("t4_dv_freed_to_zero", g_dv_arena_used_b == 0u && dv_mem == 0u);
    }

    /* =====================================================================
     * TEST 5: Zero-Slack fb_pool Native 720P vs 480P WIDE
     * ===================================================================== */
    {
        u32 sz_720  = fb_pool_mode_bytes(1280u, 720u, 0u, 0u, 2u, 720u);
        u32 sz_480w = fb_pool_mode_bytes(1280u, 720u, 0x2011u, 1u, 2u, 480u);
        u32 sz_1080 = fb_pool_mode_bytes(1920u, 1080u, 0u, 0u, 2u, 1080u);
        u32 sz_1080f = fb_pool_mode_bytes(1920u, 540u, 0u, 0u, 2u, 540u);
        chk("t5_720p_exact_14p06mb", sz_720 == 0x0E10000u);
        chk("t5_720p_saves_4p44mb_vs_18p5mb", (0x1280000u - sz_720) == 0x470000u);
        chk("t5_480w_includes_hybrid_temp", sz_480w == (sz_720 + 0x258000u));
        chk("t5_1080i_exact_42p5mb", sz_1080 == 0x2A80000u);
        chk("t5_1080f_exact_21p25mb", sz_1080f == 0x1540000u);
    }

    /* =====================================================================
     * TEST 6: No 60Hz Reclaim Thrash Under Steady Over-Cap 64MB SIM + Immediate Reset On New Alloc/Grow
     * ===================================================================== */
    sim_reset_all(128u, 66u); /* 66 MiB > 64 MiB retail cap (like 720p b30), all elastic clients at floor */
    sim_init_dev_arena_64();
    mem_arena_sweep();
    {
        mem_handle_t h_floor = {0}, h_grow = {0}, h_new = {0};
        mem_client_desc_t d_fl = make_ioc_desc(0xC301u, 64u << 10, 64u << 10, 128u << 10, 0u, MEM_ZONE_GENERAL, (u8)MM_FEAT_CULLER, 0);
        mem_client_desc_t d_gr = make_ioc_desc(0xC302u, 64u << 10, 64u << 10, 256u << 10, 0u, MEM_ZONE_GENERAL, (u8)MM_FEAT_CULLER, 0);
        mem_contract_t c_fr, c_map;
        u32 f, press_hits = 0u, rc0, kq0;
        chk("t6_bind_floor", mem_bind_client(&h_floor, &d_fl) == MEM_ST_GRANTED);
        chk("t6_bind_grow",  mem_bind_client(&h_grow,  &d_gr) == MEM_ST_GRANTED);
        /* Toggle 64MB SIM ON live (BACK+UP): runs initial reclaim once, backs off since all clients at floor */
        set_sim64 = 1u;
        mem_sim64_toggle_live();
        chk("t6_at_cap_on_toggle", g_sim64_at_cap == 1u && mem_pressure_active() == 1u);
        rc0 = g_sim64_reclaim_calls;
        kq0 = sim_krnl_queries;
        /* Run 60 consecutive frames WITH per-frame MEM_LIFE_FRAME transient alloc+release (like occ_zb/occ_log):
         * MUST invoke mem_direct_reclaim() at most ONCE (actually 0 while backed off, <= 1 if unbacked),
         * MUST do <= 2 kernel queries across 60 frames (1 per 32-frame cadence), and MUST hold pressure 60/60! */
        memset(&c_fr, 0, sizeof c_fr);
        c_fr.req.owner_id = 0xC100u; c_fr.req.align = 64u;
        c_fr.req.min_bytes = 64u << 10; c_fr.req.target_bytes = 64u << 10; c_fr.req.max_bytes = 64u << 10;
        c_fr.req.lifetime = (u8)MEM_LIFE_FRAME; c_fr.req.mem_class = (u8)MEM_CLASS_CPU;
        c_fr.req.oom_policy = (u8)MEM_OOM_REFUSE;
        c_fr.profile = (u8)MEM_PROFILE_FIXED; c_fr.zone = (u8)MEM_ZONE_GENERAL;
        for (f = 0u; f < 60u; f++) {
            mem_handle_t h_fr = {0};
            chk("t6_frame_acq", mem_acquire(&c_fr, &h_fr) == MEM_ST_GRANTED);
            mem_release(&h_fr);
            mem_frame_tick();
            if (g_sim64_at_cap == 1u && mem_pressure_active() == 1u) press_hits++;
        }
        chk("t6_60_of_60_pressure_held", press_hits == 60u);
        chk("t6_no_60hz_reclaim_thrash", (g_sim64_reclaim_calls - rc0) <= 1u);
        chk("t6_low_krnl_queries_60fr",  (sim_krnl_queries - kq0) <= 2u);
        /* Also test starting with backoff=0 over 60 consecutive frames: fires at most ONCE at frame 32! */
        mem_sim64_reclaim_cool = 0u;
        rc0 = g_sim64_reclaim_calls;
        kq0 = sim_krnl_queries;
        for (f = 0u; f < 60u; f++) {
            mem_frame_tick();
            chk("t6b_pressure_on", g_sim64_at_cap == 1u && mem_pressure_active() == 1u);
        }
        chk("t6b_at_most_one_reclaim_in_60fr", (g_sim64_reclaim_calls - rc0) == 1u);
        chk("t6b_at_most_two_queries_in_60fr", (sim_krnl_queries - kq0) <= 2u);
        chk("t6b_backoff_armed", mem_sim64_reclaim_cool > 0u);
        /* Now a new MEM_LIFE_MAP allocation arrives while backed off -> MUST reset backoff & reclaim immediately! */
        rc0 = g_sim64_reclaim_calls;
        memset(&c_map, 0, sizeof c_map);
        c_map.req.owner_id = 0xC399u; c_map.req.align = 64u;
        c_map.req.min_bytes = 64u << 10; c_map.req.target_bytes = 64u << 10; c_map.req.max_bytes = 64u << 10;
        c_map.req.lifetime = (u8)MEM_LIFE_MAP; c_map.req.mem_class = (u8)MEM_CLASS_CPU;
        c_map.req.oom_policy = (u8)MEM_OOM_REFUSE;
        c_map.profile = (u8)MEM_PROFILE_FIXED; c_map.zone = (u8)MEM_ZONE_GENERAL;
        chk("t6_new_map_alloc_ok", mem_acquire(&c_map, &h_new) == MEM_ST_GRANTED);
        chk("t6_new_alloc_triggers_reclaim_now", g_sim64_reclaim_calls == rc0 + 1u);
        /* And an elastic grow (mem_ensure) while backed off -> MUST reset backoff & reclaim immediately,
         * then return MEM_ST_BLOCKED (never grow an elastic cache past the 64 MiB cap once its floor is met!). */
        mem_sim64_reclaim_cool = MEM_SIM64_BACKOFF_FR;
        rc0 = g_sim64_reclaim_calls;
        chk("t6_elastic_grow_blocked_over_cap", mem_ensure(&h_grow, 128u << 10) == MEM_ST_BLOCKED);
        chk("t6_grow_triggers_reclaim_now", g_sim64_reclaim_calls == rc0 + 1u);
        /* An optional elastic MEM_OOM_REFUSE acquisition (e.g. GEAA seam_cpu) over cap MUST refuse cleanly with 0 spill. */
        {
            mem_handle_t h_opt = {0};
            mem_contract_t c_opt;
            u32 sp0 = g_sim64_spill_b;
            memset(&c_opt, 0, sizeof c_opt);
            c_opt.req.owner_id = 0xC118u; c_opt.req.align = 4096u;
            c_opt.req.min_bytes = 0u; c_opt.req.target_bytes = 256u << 10; c_opt.req.max_bytes = 6144u << 10;
            c_opt.req.lifetime = (u8)MEM_LIFE_MAP; c_opt.req.mem_class = (u8)MEM_CLASS_CPU;
            c_opt.req.oom_policy = (u8)MEM_OOM_REFUSE;
            c_opt.profile = (u8)MEM_PROFILE_CONTINUOUS; c_opt.zone = (u8)MEM_ZONE_GENERAL;
            chk("t6_opt_elastic_refused_over_cap", mem_acquire(&c_opt, &h_opt) == MEM_ST_REFUSED);
            chk("t6_opt_elastic_zero_spill", g_sim64_spill_b == sp0);
        }
        mem_release(&h_new); mem_release(&h_grow); mem_release(&h_floor);
    }

    if (fails) {
        printf("FAILED sim64_zero_margin (%%d failures)\n", fails);
        return 1;
    }
    printf("PASS sim64_zero_margin_suite\n");
    return 0;
}
`, ovBlock, fbBlock)

	dir := t.TempDir()
	cpath := filepath.Join(dir, "sim64_driver.c")
	if err := os.WriteFile(cpath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "sim64_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	repoSrc := filepath.Join("..", "..", "src")
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Wno-unused-function", "-I", repoSrc, cpath, "-o", exe)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Skipf("no working host C compiler found:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("sim64_driver (%s) failed: %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if !strings.Contains(out.String(), "PASS sim64_zero_margin_suite") {
		t.Fatalf("unexpected output:\n%s", out.String())
	}
}
