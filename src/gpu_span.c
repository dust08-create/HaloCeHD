/* gpu_span.c - (4): GPU span meter for mod passes (#included by occ.c after gpu_push.c, release and telem
 * builds; in normal play called by seam.c, / 041).
 *
 * gspan_begin(id) / gspan_end(id) put an NV097 GET_REPORT (0x17D0, type 1: the NV2A's nanosecond timer is stamped into
 * the 16-byte report entry when the GPU reaches it) into the push buffer through gpu_push.c, on report slots
 * of the registry (src/asm/40_gpu_timing.asm):
 *   ids 0..7  = governor (GSPAN_G12(k)): slots GSPAN_G12_SLOT0 0x600 + set * 16 + k * 2 + (0 begin / 1 end), 0x600..0x62F
 *   ids 8..15 = AA1   (GSPAN_AA1(k)): slots GSPAN_AA1_SLOT0 0x640 + set * 16 + k * 2 + end,                 0x640..0x66F
 * (governor micro-frame fence / marker slots 0x732..0x734 and its query block 0x800..0xBFF stay reserved as they are.)
 * Three sets rotate per frame like the GPU phase markers (49_gpu_markers.asm): gspan_frame(gcal), called once after
 * every Present, moves to the next set, which holds the spans of two frames ago, reads it without waiting (an entry
 * whose status is still -1 = not reached by the GPU: that span is skipped and counted in gspan_miss), and frees it for
 * the coming frame. Results: gspan_us[id] = end - begin in µs (gcal = the markers' calibration g_gcal, ns * gcal /
 * 1024000; 0 = uncalibrated 1024), gspan_valid bit id = gspan_us[id] is from the set just read (else it keeps an older
 * value). Unknown ids are ignored. As with the existing markers, a GET_REPORT the GPU reaches very late (more than two
 * frames) can land after gspan_mark re-armed the same slot three frames on; the pair is then read with a stale or a
 * mixed timestamp (an end before its begin is caught and counted in gspan_miss, other mixes are not detectable).
 * The 64-bit difference keeps the borrow from the low words: the NV2A timer runs past 2^32 ns every 4.3 s, so a pair
 * straddling such a boundary is common (emu_gpu stamps one). Cost per mark: 0x181080 (arms the entry's status, allocates its 4 KB report page
 * once) + one 2-dword reservation; no KickOff (the pass's push_kick / D3D's own kicks submit it).
 * gspan_us[id] = 0xFFFFFFFF is the overflow marker (span >= 2^32 ns or uncomputable): callers skip it as a sample.
 *
 * RULE: exactly ONE caller of gspan_frame per frame. A second call in the same frame rotates the sets twice (every
 * span is then read one frame early, as not-reached misses, and its slots re-armed under the pass still in flight); no
 * call leaves the sets unrotated. Today  the release caller is seam_post (src/seam.c), just before its
 * pass, only while a stats overlay is on screen (r1: the GEAA BUDGET judges the whole frame, not SEAM's span); in telem builds seam_frame (every Present) calls it while SEAM ran, and gpu_pass.c
 * / burst.c call it after Present while they run (seam_post then skips: SM_SKBUSY). Any other release span meter must first
 * centralise this into one per-frame call site (e.g. after Present) that every meter shares. */
#define GSPAN_N           16u
#pragma GCC push_options
#pragma GCC optimize("Os")

#define GSPAN_SETS        3u
#define GSPAN_G12(k)      (k)                 /* k = 0..7 */
#define GSPAN_AA1(k)      (8u + (k))
#define GSPAN_G12_SLOT0   0x600u              /* = the registry's equates (emu_gpu compares them) */
#define GSPAN_AA1_SLOT0   0x640u
#define GS_VIS_ENTRY      ((u32 (GC_STD *)(u32))0x181080)

u32 gspan_us[GSPAN_N];
u32 gspan_valid, gspan_miss, gspan_frames;
u32 gspan_cull_t0, gspan_cull_t1, gspan_cull_us;  /* #1206 Slice 5: raw NV2A begin/end for gm_ovlap phase subtraction */
static u32 gs_set, gs_iss[GSPAN_SETS], gs_ent[GSPAN_SETS][GSPAN_N][2];
static u32 gs_last_frame;

static u32 gspan_slot(u32 id, u32 set, u32 end)
{
    return (id < 8u ? GSPAN_G12_SLOT0 : GSPAN_AA1_SLOT0) + set * 16u + (id & 7u) * 2u + end;
}

static void gspan_mark(u32 id, u32 end)
{
    u32 e, b;
    if (id >= GSPAN_N) return;
    b = 1u << (2u * id + end);
    gs_iss[gs_set] &= ~b;
    e = gown_stamp(gspan_slot(id, gs_set, end), GOR_SPAN);      /* entry + GET_REPORT (0 inside a draw; region SPAN) */
    if (e) { gs_iss[gs_set] |= b; gs_ent[gs_set][id][end] = e; }
}
void gspan_begin(u32 id) { gspan_mark(id, 0); }
void gspan_end(u32 id) { gspan_mark(id, 1); }
/* Allocate + arm a report entry for inline push-buffer bodies (e.g. occ_hyb SLOT body) without emitting via D3D. */
u32 gspan_slot_ent(u32 id, u32 end)
{
    u32 e, b;
    if (id >= GSPAN_N || end > 1u) return 0u;
    b = 1u << (2u * id + end);
    gs_iss[gs_set] &= ~b;
    e = gown_report(gspan_slot(id, gs_set, end));
    if (e) { gs_iss[gs_set] |= b; gs_ent[gs_set][id][end] = e; }
    return e;
}

static u32 gs_ns_us(u32 ns, u32 gcal)       /* ns * gcal / 1024000 without libgcc (as gns_us) */
{
    u32 lo, hi, q;
    __asm__ ("mull %3" : "=a"(lo), "=d"(hi) : "a"(ns), "rm"(gcal));
    if (hi >= 1024000u) return 0xFFFFFFFFu;
    __asm__ ("divl %4" : "=a"(q), "=d"(hi) : "a"(lo), "d"(hi), "rm"(1024000u));
    return q;
}

/* once per frame, after Present */
void gspan_frame(u32 gcal)
{ DEV_SCOPE();
    u32 id, s, iss, fno = *(volatile const u32 *)STK_FRAME_COUNT + 1u;
    u32 trs_us = 0u, trs_ok = 0u;
    volatile const u32 *b, *e;
    if (gs_last_frame == fno) return;       /* #1206 Slice 5: idempotent once-per-frame guard across SEAM/HYB/burst */
    gs_last_frame = fno;
    gspan_cull_us = 0u;
    s = gs_set + 1u;
    if (s == GSPAN_SETS) s = 0;
    if (!gcal) gcal = 1024u;
    iss = gs_iss[s]; gspan_valid = 0;
    for (id = 0; id < GSPAN_N; id++) {
        if (((iss >> (2u * id)) & 3u) != 3u) continue;
        b = (volatile const u32 *)gs_ent[s][id][0]; e = (volatile const u32 *)gs_ent[s][id][1];
        if (b[3] == 0xFFFFFFFFu || e[3] == 0xFFFFFFFFu) { gspan_miss++; continue; }
        {
            u32 lo = e[0] - b[0], hi = e[1] - b[1] - (e[0] < b[0]);
            if ((s32)hi < 0) { gspan_miss++; continue; }            /* end before begin: not a pair from one frame */
            gspan_us[id] = hi ? 0xFFFFFFFFu : gs_ns_us(lo, gcal);
            gspan_valid |= 1u << id;
            if (gspan_us[id] != 0xFFFFFFFFu && gspan_us[id] < 1000000u) {
                if (id == GSPAN_G12(1)) {                           /* #1206 Slice 5: single-writer PQ_CULL_GPU */
                    gspan_cull_t0 = b[0]; gspan_cull_t1 = e[0]; gspan_cull_us = gspan_us[id];
                    pf_us[PQ_CULL_GPU] = gspan_us[id]; pf_r3_push(PQ_CULL_GPU, gspan_us[id]);
                    pf_ps[PQ_CULL_GPU] += gspan_us[id]; pf_pn[PQ_CULL_GPU]++;
                } else if (id == GSPAN_AA1(4)) {                    /* #1206 Slice 5: single-writer PQ_SEAM_GPU */
                    pf_us[PQ_SEAM_GPU] = gspan_us[id]; pf_r3_push(PQ_SEAM_GPU, gspan_us[id]);
                    pf_ps[PQ_SEAM_GPU] += gspan_us[id]; pf_pn[PQ_SEAM_GPU]++;
                } else if (id == GSPAN_G12(2)) {                    /* #1286 S2: isolated GPU particle pass PQ_PTL_GPU */
                    pf_us[PQ_PTL_GPU] = gspan_us[id]; pf_r3_push(PQ_PTL_GPU, gspan_us[id]);
                    pf_ps[PQ_PTL_GPU] += gspan_us[id]; pf_pn[PQ_PTL_GPU]++;
                } else if (id == GSPAN_G12(3) || id == GSPAN_G12(4)) { /* #1298 S1: sorted transparent geometry */
                    trs_us += gspan_us[id]; trs_ok = 1u;
                }
            }
        }
    }
    if (trs_ok) {
        pf_us[PQ_TRS_GPU] = trs_us; pf_r3_push(PQ_TRS_GPU, trs_us);
        pf_ps[PQ_TRS_GPU] += trs_us; pf_pn[PQ_TRS_GPU]++;
    }
    gs_iss[s] = 0;
    gs_set = s;
    gspan_frames++;
}

static __attribute__((used, noinline)) void gspan_ptl_b(void) { gspan_begin(GSPAN_G12(2)); }
static __attribute__((used, noinline)) void gspan_ptl_e(void) { gspan_end(GSPAN_G12(2)); }
static __attribute__((used, noinline)) void gspan_trs_a_b(void) { gspan_begin(GSPAN_G12(3)); }
static __attribute__((used, noinline)) void gspan_trs_a_e(void) { gspan_end(GSPAN_G12(3)); }
static __attribute__((used, noinline)) void gspan_trs_b_b(void) { gspan_begin(GSPAN_G12(4)); }
static __attribute__((used, noinline)) void gspan_trs_b_e(void) { gspan_end(GSPAN_G12(4)); }

/* #1286 S2 + #1298 S1: isolate particles (0x59D80+0x110C80) and sorted transparent geometry
 * (0x5E270 pre-water @0x5D805 and post-water @0x5D85A, stdcall ret 4; excluding decals & water). */
__asm__(".text\n"
        ".globl gm_ptl_b\n"
        "gm_ptl_b:\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_ptl_b\n"
        "    popfl\n"
        "    popal\n"
        "    jmp  0x59D80\n"
        ".globl gm_ptl_e\n"
        "gm_ptl_e:\n"
        "    call 0x110C80\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_ptl_e\n"
        "    popfl\n"
        "    popal\n"
        "    ret\n"
        ".globl gm_trs_a\n"
        "gm_trs_a:\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_trs_a_b\n"
        "    popfl\n"
        "    popal\n"
        "    pushl 4(%esp)\n"
        "    call  0x5E270\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_trs_a_e\n"
        "    popfl\n"
        "    popal\n"
        "    ret   $4\n"
        ".globl gm_trs_b\n"
        "gm_trs_b:\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_trs_b_b\n"
        "    popfl\n"
        "    popal\n"
        "    pushl 4(%esp)\n"
        "    call  0x5E270\n"
        "    pushal\n"
        "    pushfl\n"
        "    call gspan_trs_b_e\n"
        "    popfl\n"
        "    popal\n"
        "    ret   $4\n");
#pragma GCC pop_options
