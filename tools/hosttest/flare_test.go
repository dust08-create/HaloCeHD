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

const flareDriver = `
#define H7_FLARE_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "memory.h"

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int16_t  s16;
typedef int32_t  s32;

#define OW 256
#define OH 144
#define QK (0.02f * 65535.0f)

typedef u32 flr_rep_t; /* 1-based slot+1 token (0 = none / Hi-Z occluded) */

#define GOR_FLR   27u
#define GO_REPORT 0x08u

static s32  host_queue_n;
static u32  pbc_mapgen;
static u32  occ_valid;
static u32  rtype;
static float cP[3], cF[3] = { 0.0f, 0.0f, 1.0f };
static s32  host_vp[4] = { 0, 0, 1280, 720 };

static u8   host_pb_pool[64];
static u8  *host_queue_pb[1024];

static u32  host_mem_refuse;
static u8   host_ring_mem[16384] __attribute__((aligned(64)));
static u32  host_mem_acq_cnt;

static u32  host_kicks;
static u32  host_emit_cnt;
static u32  host_emit_fail;
static u32  host_push_fail;
static u32  host_endvis_fb;
static u32  host_slot_landed[1024];
static u32  host_slot_passed[1024];
static u32  host_slot_armed[1024];
static u32  host_slot_overwrites;

/* Trace of production flr_emit_quad() event ordering & emitted NV2A pushbuffer dwords */
enum {
    EV_BEG_VIS = 1u,
    EV_D3D_BEG = 2u,
    EV_D3D_V4F = 3u,
    EV_D3D_END = 4u,
    EV_REPORT  = 5u,
    EV_PUSH    = 6u,
    EV_END_VIS = 7u
};
static u32  host_ev[64];
static u32  host_ev_n;
static u32  host_pb_words[64];
static u32  host_pb_n;
static u32  host_pb_expect;
static u32  host_pb_cur;
static u32  host_gown_open;
static u32  host_gown_end_cls;
static float host_last_quad[8];
static u32  host_v4f_idx;

static u32  host_proj_ok = 1u;
static float host_proj_ctr[3] = { 640.0f, 360.0f, 0.5f };
static float host_proj_half[2] = { 10.0f, 10.0f };
static int  host_box_hid;
static float host_last_box[5];

#define FLR_QUEUE_N             host_queue_n
#define FLR_ENTRY_PB_BY_IDX(i)  (host_queue_pb[(i)])
#define FLR_REP_PASSED(e)       (host_slot_passed[(e) - 1u])
#define FLR_BEG_VIS()           host_beg_vis()
#define FLR_END_VIS(s)          host_end_vis((s))
#define FLR_D3D_BEG(t)          host_d3d_beg((t))
#define FLR_D3D_V4F(r,x,y,z,w)  host_d3d_v4f((r),(x),(y),(z),(w))
#define FLR_D3D_END()           host_d3d_end()
#define PUSH_HDR(m, c)          host_push_emit(((u32)(c) << 18) | (u32)(m))
#define PUSH_EMIT(v)            host_push_emit((u32)(v))

static inline int floori(float v) { int i = (int)v; return i - (v < (float)i); }

static void host_ev_push(u32 ev)
{
    if (host_ev_n < 64u) host_ev[host_ev_n++] = ev;
}

uint32_t mem_acquire(const mem_contract_t *c, mem_handle_t *h)
{
    host_mem_acq_cnt++;
    if (host_mem_refuse || !c || !h) { if (h) memset(h, 0, sizeof *h); return (uint32_t)MEM_ST_REFUSED; }
    h->id = 1u;
    h->base_addr = (uint32_t)(uintptr_t)host_ring_mem;
    h->granted_bytes = c->req.target_bytes;
    return (uint32_t)MEM_ST_GRANTED;
}

static u32 gown_landed(flr_rep_t e) { return e ? host_slot_landed[e - 1u] : 0u; }
static u32 gown_rawok(void) { return 1u; }
static void gown_begin(u32 region) { (void)region; host_gown_open++; }
static void gown_end(u32 region, u32 cls) { (void)region; host_gown_open--; host_gown_end_cls = cls; }
static flr_rep_t gown_report(u32 slot)
{
    host_ev_push(EV_REPORT);
    if (host_emit_fail || slot >= 1024u) return 0u;
    if (host_slot_armed[slot] && !host_slot_landed[slot]) host_slot_overwrites++;
    host_slot_armed[slot] = 1u;
    host_slot_landed[slot] = 0u;
    /* Match real 0x181080: ONLY arms e[3] = -1; leaves stale e[2] (host_slot_passed[slot]) untouched! */
    host_emit_cnt++;
    return slot + 1u;
}
static void host_beg_vis(void) { host_ev_push(EV_BEG_VIS); host_v4f_idx = 0u; }
static void host_d3d_beg(u32 t) { (void)t; host_ev_push(EV_D3D_BEG); }
static void host_d3d_v4f(u32 r, float x, float y, float z, float w)
{
    (void)r; (void)z; (void)w;
    host_ev_push(EV_D3D_V4F);
    if (host_v4f_idx < 4u) {
        host_last_quad[host_v4f_idx * 2u + 0u] = x;
        host_last_quad[host_v4f_idx * 2u + 1u] = y;
    }
    host_v4f_idx++;
}
static void host_d3d_end(void) { host_ev_push(EV_D3D_END); }
static void host_end_vis(u32 slot) { (void)slot; host_endvis_fb++; host_ev_push(EV_END_VIS); }
static u32 *push_begin(u32 n)
{
    if (host_push_fail) return 0;
    host_pb_expect = n;
    host_pb_cur = 0u;
    return host_pb_words;
}
static void host_push_emit(u32 v)
{
    if (host_pb_n < 64u) host_pb_words[host_pb_n++] = v;
    host_pb_cur++;
}
static int push_end(void)
{
    host_ev_push(EV_PUSH);
    return host_pb_cur == host_pb_expect;
}
static void push_kick(void) { host_kicks++; }
static int box_hidden(float x0, float y0, float x1, float y1, float qn)
{
    host_last_box[0] = x0; host_last_box[1] = y0; host_last_box[2] = x1; host_last_box[3] = y1; host_last_box[4] = qn;
    return host_box_hid;
}
static u32 flr_project(const float *pos, float radius, float ctr[3], float half[2])
{
    (void)pos; (void)radius;
    if (!host_proj_ok) return 0u;
    ctr[0] = host_proj_ctr[0]; ctr[1] = host_proj_ctr[1]; ctr[2] = host_proj_ctr[2];
    half[0] = host_proj_half[0]; half[1] = host_proj_half[1];
    return 1u;
}
static void flr_viewport(s32 *vx, s32 *vy, s32 *vw, s32 *vh)
{
    *vx = host_vp[0]; *vy = host_vp[1]; *vw = host_vp[2]; *vh = host_vp[3];
}

/* On 64-bit hosts, mem_handle_t.base_addr is u32, so keep flr_ring pre-pointed at host_ring_mem. */
#define flr_ring_ensure flr_ring_ensure_xbox
#include "flare.c"
#undef flr_ring_ensure

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

static void host_reset_all(void)
{
    memset(flr_bk, 0, sizeof flr_bk);
    memset(host_pb_pool, 0, sizeof host_pb_pool);
    memset(host_slot_landed, 0, sizeof host_slot_landed);
    memset(host_slot_passed, 0, sizeof host_slot_passed);
    memset(host_slot_armed, 0, sizeof host_slot_armed);
    flr_ring = (struct flr_rec *)host_ring_mem; /* 64-bit safe host backing */
    flr_rd = 0u; flr_wr = 0u; flr_pending_n = 0u; flr_open_bank = -1;
    flr_batch_emitted = 0u; flr_mapgen_seen = pbc_mapgen;
    flr_st_tested = flr_st_gpu = flr_st_hiz = flr_st_drained = 0u;
    flr_bank_busy = flr_overflow = flr_emit_fail = flr_map_flushes = flr_partial_wait = 0u;
    host_kicks = host_emit_cnt = host_slot_overwrites = host_emit_fail = host_push_fail = host_endvis_fb = 0u;
    host_ev_n = host_pb_n = host_gown_open = host_gown_end_cls = 0u;
    host_proj_ok = 1u; host_box_hid = 0; occ_valid = 0u; flr_hiz_on = 1u; flr_wfi_on = 1u;
    host_proj_ctr[0] = 640.0f; host_proj_ctr[1] = 360.0f; host_proj_ctr[2] = 0.5f;
    host_proj_half[0] = 10.0f; host_proj_half[1] = 10.0f;
}

static void land_bank(u32 b, u32 passed)
{
    u32 j;
    for (j = 0u; j < (u32)flr_bk[b].gpu_n; j++) {
        u32 slot = b * FLR_BANK_SLOTS + j;
        host_slot_passed[slot] = passed;
        host_slot_landed[slot] = 1u;
    }
}

int main(void)
{
    float p_far[3] = { 0.0f, 0.0f, 20.0f };
    float p_near[3] = { 0.0f, 0.0f, 0.4f };

    /* 1. Exact flr_entry_pb address formula (hi >= 0 table 0x2BFFD2, hi < 0 table 0x27FFB0 + negative lo movsx). */
    {
        u8 ent[0x28];
        memset(ent, 0, sizeof ent);
        *(u16 *)(ent + 0x1Eu) = 2u; *(s16 *)(ent + 0x20u) = 3; ent[0x22u] = 0x81u; /* wf=1 */
        eq("pb_pos", (u32)(uintptr_t)flr_entry_pb(ent), 0x2BFFD2u + 2u * 0x22u + 3u * 4u + 1u);
        *(u16 *)(ent + 0x1Eu) = 0x8001u; *(s16 *)(ent + 0x20u) = 5; ent[0x22u] = 2u;
        eq("pb_neg_lo_pos", (u32)(uintptr_t)flr_entry_pb(ent), 0x27FFB0u + ((1u << 16) | 5u) * 4u + 2u);
        *(u16 *)(ent + 0x1Eu) = 0x8002u; *(s16 *)(ent + 0x20u) = -1; ent[0x22u] = 0u;
        eq("pb_neg_lo_neg", (u32)(uintptr_t)flr_entry_pb(ent), 0x27FFB0u + ((((u32)2u << 16) | 0xFFFFFFFFu) * 4u));
    }

    /* 2. Exact stock smoother curve + MSAA overflow safety. */
    {
        u8 b = 0u;
        flr_smooth_byte(&b, 400u, 400);  eq("sm_rise1", b, 63u);  /* (0*3 + 255) >> 2 */
        flr_smooth_byte(&b, 800u, 400);  eq("sm_msaa_clamp", b, 111u); /* passed > expected -> 255 */
        flr_smooth_byte(&b, 100u, 400);  eq("sm_fall", b, 87u);   /* target=64, (111+64)>>1=87 */
        flr_smooth_byte(&b, 0u, 400);    eq("sm_zero_snap", b, 0u);
        b = 99u;
        flr_smooth_byte(&b, 200u, 0);    eq("sm_exp0", b, 0u);
    }

    /* 3. 3-bank rotation, 2-frame-deep async FIFO drain, persistent pb under queue reordering, zero snap-to-zero on late banks. */
    host_reset_all();
    host_queue_n = 2;
    host_queue_pb[0] = &host_pb_pool[10];
    host_queue_pb[1] = &host_pb_pool[20];
    host_pb_pool[10] = 100u; host_pb_pool[20] = 100u;

    /* Frame 0: issue bank 0 (2 flares -> 1 single kick). */
    flr_update();
    eq("f0_qclear", (u32)host_queue_n, 0u);
    flr_batch_begin();
    eq("f0_exp0", (u32)flr_test_c(0u, p_far, 0.5f), 400u);
    eq("f0_exp1", (u32)flr_test_c(1u, p_far, 0.5f), 400u);
    flr_batch_end();
    eq("f0_kicks", host_kicks, 1u);
    eq("f0_bk0_gpu", (u32)flr_bk[0].gpu_n, 2u);

    /* Frame 1: bank 0 NOT landed yet -> zero snap-to-zero! Reorder queue (swap 10 & 20) and issue bank 1. */
    flr_update();
    eq("f1_pend", flr_pending_n, 1u);
    eq("f1_late_pb10", host_pb_pool[10], 100u);
    eq("f1_late_pb20", host_pb_pool[20], 100u);
    host_queue_pb[0] = &host_pb_pool[20];
    host_queue_pb[1] = &host_pb_pool[10];
    flr_batch_begin();
    (void)flr_test_c(0u, p_far, 0.5f); /* bank 1, slot 340 -> pb[20] */
    (void)flr_test_c(1u, p_far, 0.5f); /* bank 1, slot 341 -> pb[10] */
    flr_batch_end();
    eq("f1_bk1_gpu", (u32)flr_bk[1].gpu_n, 2u);

    /* Land bank 0 ONLY: slot 0 (pb[10]) = 400 (full), slot 1 (pb[20]) = 0 (occluded). Bank 1 still pending! */
    host_slot_passed[0] = 400u; host_slot_landed[0] = 1u;
    host_slot_passed[1] = 0u;   host_slot_landed[1] = 1u;

    /* Frame 2: drains bank 0 -> pb[10] rises (100*3+255)>>2 = 138, pb[20] snaps to 0 (despite queue swap!). Issue bank 2. */
    flr_update();
    eq("f2_pb10", host_pb_pool[10], 138u);
    eq("f2_pb20", host_pb_pool[20], 0u);
    eq("f2_pend", flr_pending_n, 1u);
    eq("f2_rd", flr_rd, 1u);
    flr_batch_begin();
    (void)flr_test_c(0u, p_far, 0.5f); /* bank 2, slot 680 -> pb[20] */
    /* Split-screen window 2 in same frame appends to bank 2 cleanly! */
    flr_batch_end();
    flr_batch_begin();
    (void)flr_test_c(1u, p_far, 0.5f); /* bank 2, slot 681 -> pb[10] */
    flr_batch_end();
    eq("f2_bk2_split_gpu", (u32)flr_bk[2].gpu_n, 2u);

    /* Frame 3: bank 1 & 2 still pending -> open bank 0 wraps around cleanly! */
    flr_update();
    eq("f3_pend", flr_pending_n, 2u);
    flr_batch_begin();
    eq("f3_wrap_bk0", (u32)flr_open_bank, 0u);
    (void)flr_test_c(0u, p_far, 0.5f);
    flr_batch_end();

    /* 4. Bank-busy guard: all 3 banks pending (none landed) -> refuses reuse without overwriting slots. */
    flr_update();
    eq("busy_pend3", flr_pending_n, 3u);
    {
        u32 emits_before = host_emit_cnt;
        flr_batch_begin();
        eq("busy_cnt", flr_bank_busy, 1u);
        eq("busy_open_neg", flr_open_bank < 0, 1u);
        eq("busy_ret_exp", (u32)flr_test_c(0u, p_far, 0.5f), 400u); /* sun_glow preserved */
        flr_batch_end();
        eq("busy_no_emit", host_emit_cnt, emits_before);
        eq("busy_no_overwrite", host_slot_overwrites, 0u);
    }

    /* 5. Hi-Z pre-cull: skips GPU query, returns 0, respects FIFO barrier behind older pending GPU bank. */
    host_reset_all();
    occ_valid = 1u;
    host_pb_pool[5] = 200u;
    host_queue_pb[0] = &host_pb_pool[5];

    /* Frame 0: visible on GPU (pending in bank 0). */
    host_box_hid = 0;
    flr_update();
    flr_batch_begin();
    eq("hiz_f0_vis", (u32)flr_test_c(0u, p_far, 0.5f), 400u);
    flr_batch_end();
    eq("hiz_f0_gpu", flr_st_gpu, 1u);

    /* Frame 1: flare goes behind wall -> Hi-Z pre-culls (0 GPU emits, returns 0, records in bank 1). */
    host_box_hid = 1;
    flr_update();
    flr_batch_begin();
    eq("hiz_f1_occ_ret0", (u32)flr_test_c(0u, p_far, 0.5f), 0u);
    flr_batch_end();
    eq("hiz_f1_no_gpu", flr_st_gpu, 1u);
    eq("hiz_f1_cnt", flr_st_hiz, 1u);
    /* Near camera (vz <= r + 0.5) must bypass Hi-Z even if box_hidden==1. */
    flr_batch_begin();
    eq("hiz_near_bypass", (u32)flr_test_c(0u, p_near, 0.5f), 400u);
    flr_batch_end();

    /* Check FIFO barrier: bank 1 had a GPU query from p_near; test pure-Hi-Z bank 2 behind pending bank 0. */
    host_reset_all();
    occ_valid = 1u;
    host_pb_pool[5] = 200u;
    host_queue_pb[0] = &host_pb_pool[5];
    host_box_hid = 0;
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end(); /* bank 0: GPU pending */
    host_box_hid = 1;
    flr_update(); flr_batch_begin(); eq("hiz_only_ret0", (u32)flr_test_c(0u, p_far, 0.5f), 0u); flr_batch_end(); /* bank 1: Hi-Z only (gpu_n==0) */
    flr_update(); /* bank 0 STILL pending -> bank 1 must NOT overtake bank 0 */
    eq("hiz_fifo_hold", host_pb_pool[5], 200u);
    eq("hiz_fifo_pend2", flr_pending_n, 2u);
    land_bank(0u, 400u); /* bank 0 lands with visible=400, THEN bank 1 drains Hi-Z=0 -> final pb MUST be 0! */
    flr_update();
    eq("hiz_fifo_final0", host_pb_pool[5], 0u);
    eq("hiz_fifo_pend0", flr_pending_n, 0u);

    /* 6. Map change (pbc_mapgen): marks pending banks stale, keeps NV2A slots pinned until landed, writes ZERO stale *pb. */
    host_reset_all();
    host_pb_pool[7] = 123u;
    host_queue_pb[0] = &host_pb_pool[7];
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end();
    flr_update(); /* bank 0 pending */
    pbc_mapgen++;
    flr_update(); /* map changed -> bank 0 stale, still pending (slots pinned) */
    eq("map_stale", (u32)flr_bk[0].stale, 1u);
    eq("map_still_pend", flr_pending_n, 1u);
    host_pb_pool[7] = 77u; /* new map value at same address */
    land_bank(0u, 0u);     /* old map result lands as 0 */
    flr_update();          /* bank 0 frees WITHOUT overwriting 77! */
    eq("map_no_clobber", host_pb_pool[7], 77u);
    eq("map_freed", flr_pending_n, 0u);
    eq("map_no_overwrite", host_slot_overwrites, 0u);

    /* 7. L1 mem_acquire contract acquires 12 KB fixed ring cleanly. */
    host_reset_all();
    flr_ring = 0;
    host_mem_refuse = 0u;
    host_mem_acq_cnt = 0u;
    flr_ring_ensure_xbox();
    eq("acq_cnt", host_mem_acq_cnt, 1u);
    eq("acq_bytes", flr_h_ring.granted_bytes, FLR_CONTRACT_BYTES);

    /* 8. #1459 regression: partial-landing bank with stale e[2]==0 on camera pan must NOT snap *pb=0! */
    host_reset_all();
    host_pb_pool[1] = 255u; /* 343 Guilty Spark in open air */
    host_pb_pool[2] = 255u; /* world flare in open air */
    host_queue_pb[0] = &host_pb_pool[1];
    host_queue_pb[1] = &host_pb_pool[2];
    /* Pre-seed slot 0 with stale e[2]=0 from an occluded flare 3 frames ago (0x181080 leaves e[2] untouched!). */
    host_slot_passed[0] = 0u;
    host_slot_passed[1] = 400u;
    flr_update();
    flr_batch_begin();
    (void)flr_test_c(0u, p_far, 0.5f); /* slot 0 -> pb[1] */
    (void)flr_test_c(1u, p_far, 0.5f); /* slot 1 (last_entry) -> pb[2] */
    flr_batch_end();

    /* Simulate out-of-order retirement: last_entry (slot 1) lands first while slot 0 is still e[3]==-1 (stale e[2]==0). */
    host_slot_landed[1] = 1u;
    host_slot_landed[0] = 0u;
    flr_update();
    eq("p1459_hold_pb1", host_pb_pool[1], 255u);       /* MUST NOT snap to 0 from stale e[2]==0! */
    eq("p1459_hold_pend", flr_pending_n, 1u);          /* Bank 0 MUST remain pinned until slot 0 lands! */
    eq("p1459_partial_cnt", flr_partial_wait, 1u);     /* Diagnostic counter recorded partial wait */
    /* Now slot 0 finishes retiring with passed=400 -> drain succeeds with *pb==255 intact. */
    host_slot_passed[0] = 400u;
    host_slot_landed[0] = 1u;
    flr_update();
    eq("p1459_land_pb1", host_pb_pool[1], 255u);
    eq("p1459_land_pb2", host_pb_pool[2], 255u);
    eq("p1459_land_pend", flr_pending_n, 0u);

    /* 9. #1459 regression: exact flr_emit_quad() NV2A pushbuffer ordering & WAIT_FOR_IDLE bracketing. */
    host_reset_all();
    host_queue_pb[0] = &host_pb_pool[3];
    flr_update();
    flr_batch_begin();
    (void)flr_test_c(0u, p_far, 0.5f);
    flr_batch_end();
    /* Order: BEG_VIS, D3D_BEG, 4x D3D_V4F, D3D_END, REPORT (after D3D_END like 0x181C30!), PUSH (WFI+ZPASS=0+GET_REPORT+WFI) */
    eq("p1459_ev_n", host_ev_n, 9u);
    eq("p1459_ev0_begvis", host_ev[0], EV_BEG_VIS);
    eq("p1459_ev1_d3dbeg", host_ev[1], EV_D3D_BEG);
    eq("p1459_ev6_d3dend", host_ev[6], EV_D3D_END);
    eq("p1459_ev7_report", host_ev[7], EV_REPORT);
    eq("p1459_ev8_push",   host_ev[8], EV_PUSH);
    eq("p1459_gown_bal",   host_gown_open, 0u);
    eq("p1459_gown_cls",   host_gown_end_cls, GO_REPORT);
    eq("p1459_pb_n",       host_pb_n, 7u);
    eq("p1459_pb0_wfi1",   host_pb_words[0], (1u << 18) | 0x0110u);
    eq("p1459_pb1_z",      host_pb_words[1], 0u);
    eq("p1459_pb2_zpass",  host_pb_words[2], (2u << 18) | 0x17CCu);
    eq("p1459_pb3_off",    host_pb_words[3], 0u);
    eq("p1459_pb4_getrep", host_pb_words[4], (1u & 0x02FFFFFFu) | 0x01000000u);
    eq("p1459_pb5_wfi2",   host_pb_words[5], (1u << 18) | 0x0110u);
    eq("p1459_pb6_z2",     host_pb_words[6], 0u);
    eq("p1459_no_fb",      host_endvis_fb, 0u);

    /* Verify flr_wfi_on=0 emits compact 3-dword packet; push failure falls back to FLR_END_VIS; report failure still disables ZPASS. */
    host_reset_all();
    flr_wfi_on = 0u;
    host_queue_pb[0] = &host_pb_pool[3];
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end();
    eq("p1459_nowfi_n",    host_pb_n, 3u);
    eq("p1459_nowfi_hdr",  host_pb_words[0], (2u << 18) | 0x17CCu);

    host_reset_all();
    host_push_fail = 1u;
    host_queue_pb[0] = &host_pb_pool[3];
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end();
    eq("p1459_pushfail_fb", host_endvis_fb, 1u);

    host_reset_all();
    host_emit_fail = 1u;
    host_queue_pb[0] = &host_pb_pool[3];
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end();
    eq("p1459_repfail_cnt", flr_emit_fail, 1u);
    eq("p1459_repfail_off", host_pb_n, 2u);
    eq("p1459_repfail_hdr", host_pb_words[0], (1u << 18) | 0x17CCu);
    eq("p1459_repfail_val", host_pb_words[1], 0u);

    /* 10. #1459 regression: stock 0x63C00 floor(v) (not floor(v+0.5)) and half<1.0f clamping (even negative half). */
    host_reset_all();
    host_queue_pb[0] = &host_pb_pool[4];
    host_proj_ctr[0] = 100.7f; host_proj_ctr[1] = 200.8f; host_proj_ctr[2] = 0.5f;
    host_proj_half[0] = 1.2f;  host_proj_half[1] = -0.5f; /* half[1] < 1.0f clamps to 1.0f, NOT rejected! */
    flr_update();
    flr_batch_begin();
    /* x0=floor(99.5)=99, x1=floor(101.9)=101 (dx=2); y0=floor(199.8)=199, y1=floor(201.8)=201 (dy=2) -> area=4 */
    eq("p1459_floor_area", (u32)flr_test_c(0u, p_far, 0.5f), 4u);
    eq("p1459_floor_x0", (u32)(s32)host_last_quad[0], 99u);
    eq("p1459_floor_y0", (u32)(s32)host_last_quad[1], 199u);
    eq("p1459_floor_x1", (u32)(s32)host_last_quad[4], 101u);
    eq("p1459_floor_y1", (u32)(s32)host_last_quad[5], 201u);
    flr_batch_end();

    /* 11. #1459 regression: mirror-opened bank does not block main-window flr_batch_begin() from draining newly landed bank. */
    host_reset_all();
    host_pb_pool[8] = 100u;
    host_queue_pb[0] = &host_pb_pool[8];
    flr_update(); flr_batch_begin(); (void)flr_test_c(0u, p_far, 0.5f); flr_batch_end(); /* bank 0 issued */
    flr_update(); /* bank 0 pending (not landed yet) */
    flr_batch_begin(); /* mirror pass opens bank 1 (count=0) */
    flr_batch_end();
    land_bank(0u, 400u); /* bank 0 lands between mirror pass and main window */
    flr_batch_begin(); /* main window must still drain bank 0 even though flr_open_bank == 1! */
    eq("p1459_mirror_drain_pb", host_pb_pool[8], 138u);
    eq("p1459_mirror_drain_pend", flr_pending_n, 0u);
    flr_batch_end();

    if (fails) return 1;
    puts("ok");
    return 0;
}
`

func TestFlareAsyncRing(t *testing.T) {
	incDir := filepath.Join("..", "..", "src")
	dir := t.TempDir()
	src := filepath.Join(dir, "flare_driver.c")
	if err := os.WriteFile(src, []byte(flareDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "flare_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-I", incDir, src, "-o", exe}
		cmd := exec.Command(cc, args...)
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
		t.Skipf("no host C compiler available (set H7_HOST_CC):\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("output = %q, want %q", got, "ok")
	}
}
