/* ep_wd_gpu.h - GPU-progress-gated watchdog pet helper (#763 Recovery PR 4).
 * TELEM-only (0 B release/playtest). New header: zero conflict with ep_wd.c.
 * Tracks NV2A PFIFO DMA PUT/GET deltas with a single snapshot check per frame;
 * never polls or writes MMIO. Caller skips petting when this returns 0u so
 * both OXOS IRQ0 and EP watchdogs trip on Case 5 NV2A wedges even if CPU spins. */
#ifndef H7_EP_WD_GPU_H
#define H7_EP_WD_GPU_H
#ifdef TELEM

#define EP_WD_PFIFO_DMA_PUT        0xFD003240u
#define EP_WD_PFIFO_DMA_GET        0xFD003244u
#define EP_WD_GPU_STALL_MS_DEFAULT 3000u

struct ep_wd_gpu_state {
    u32 initialized;
    u32 last_get;
    u32 last_progress_ms;
};

static inline void ep_wd_gpu_reset(struct ep_wd_gpu_state *st)
{
    if (!st)
        return;
    st->initialized = 0u;
    st->last_get = 0u;
    st->last_progress_ms = 0u;
}

/* Single snapshot check per frame.
 * Returns 1u (healthy): GPU idle (put == get), get advanced, or elapsed < stall_ms.
 * Returns 0u (wedged):  put != get and get unchanged for >= stall_ms (wrap-safe). */
static inline u32 ep_wd_gpu_progress_ok_s(struct ep_wd_gpu_state *st,
                                          u32 put, u32 get,
                                          u32 now_ms, u32 stall_ms)
{
    u32 elapsed;
    if (!st)
        return 1u;
    if (!st->initialized) {
        st->initialized = 1u;
        st->last_get = get;
        st->last_progress_ms = now_ms;
        return 1u;
    }
    if (put == get || get != st->last_get) {
        st->last_get = get;
        st->last_progress_ms = now_ms;
        return 1u;
    }
    elapsed = now_ms - st->last_progress_ms;
    return (elapsed < stall_ms) ? 1u : 0u;
}

static struct ep_wd_gpu_state g_ep_wd_gpu_state;

static inline u32 ep_wd_gpu_progress_ok(u32 put, u32 get, u32 now_ms, u32 stall_ms)
{
    return ep_wd_gpu_progress_ok_s(&g_ep_wd_gpu_state, put, get, now_ms, stall_ms);
}


/* #763 Row #12: per-Present NV2A PCRTC/PGRAPH scanout-sanity state machine (TELEM-only, 0 B release/playtest).
 * Alignment is 32 B (0x1Fu) so interlaced field offsets (front +/- pitch/2, spec 22_nv2a_display.md s8.5)
 * never false-count; PGRAPH fatal criterion mirrors gown_dpc_hook in src/gpu_own.c:597-600. */
#define EP_WD_NV_PCRTC_START        0xFD600800u
#define EP_WD_NV_PGRAPH_INTR        0xFD400100u
#define EP_WD_NV_PGRAPH_NSOURCE     0xFD400108u
#define EP_WD_NV_PGRAPH_TRAPPED     0xFD400704u
#define EP_WD_SCANOUT_MIN_PHYS      0x00100000u /* above low 1 MB */
#define EP_WD_SCANOUT_MAX_PHYS      0x08000000u /* <= 128 MB Xbox RAM ceiling */
#define EP_WD_PGRAPH_ERR_NOTIFY     0x00100001u /* PGRAPH_INTR bits 0 | 20 (src/gpu_own.c:598) */
#define EP_WD_SCANOUT_BAD_LIMIT     3u

struct ep_wd_scanout_state {
    u32 bad_streak;
    u32 last_bad_pcrtc;
    u32 last_bad_pgraph;
};

static inline void ep_wd_scanout_reset(struct ep_wd_scanout_state *st)
{
    if (!st) return;
    st->bad_streak = 0u;
    st->last_bad_pcrtc = 0u;
    st->last_bad_pgraph = 0u;
}

static inline u32 ep_wd_pgraph_fatal(u32 intr, u32 nsource, u32 trapped_addr)
{
    return ((intr & EP_WD_PGRAPH_ERR_NOTIFY) != 0u) &&
           (nsource != 0u) &&
           ((nsource & 0x40u) == 0u) &&
           ((trapped_addr & 0x1FFCu) != 0x100u);
}

/* Returns 1u while scanout is healthy (or below N-frame debounce), 0u when >= limit consecutive frames fail. */
static inline u32 ep_wd_scanout_ok_s(struct ep_wd_scanout_state *st, u32 pcrtc_start, u32 pgraph_fatal, u32 limit)
{
    u32 bad_pcrtc = (pcrtc_start < EP_WD_SCANOUT_MIN_PHYS) ||
                    (pcrtc_start >= EP_WD_SCANOUT_MAX_PHYS) ||
                    ((pcrtc_start & 0x1Fu) != 0u);
    if (!st) return 1u;
    if (!bad_pcrtc && !pgraph_fatal) {
        st->bad_streak = 0u;
        return 1u;
    }
    st->last_bad_pcrtc = pcrtc_start;
    st->last_bad_pgraph = pgraph_fatal;
    st->bad_streak++;
    return (st->bad_streak < (limit ? limit : EP_WD_SCANOUT_BAD_LIMIT)) ? 1u : 0u;
}

/* #763 Row #9: per-Present NVNet MAC TX/RX stall detector (TELEM-only, 0 B release/playtest).
 * NvTxControl = 0xFEF00084 (bit 0 = TX start), NvRxControl = 0xFEF00094 (bit 0 = RX start; 0x08C is packet filter). */
#define EP_WD_NVNET_TX_CTL          0xFEF00084u
#define EP_WD_NVNET_RX_CTL          0xFEF00094u
#define EP_WD_NIC_BAD_LIMIT         3u

struct ep_wd_nic_state {
    u32 bad_streak;
    u32 soft_restores;
};

static inline void ep_wd_nic_reset(struct ep_wd_nic_state *st)
{
    if (!st) return;
    st->bad_streak = 0u;
    st->soft_restores = 0u;
}

/* Returns: 0u = healthy, 1u = soft-restore TX/RX control bits now, 2u = recovery threshold reached (fire L4). */
static inline u32 ep_wd_nic_step_s(struct ep_wd_nic_state *st, u32 tx_ctl, u32 rx_ctl, u32 skip_soft_restore, u32 limit)
{
    u32 down = ((tx_ctl & 1u) == 0u) || ((rx_ctl & 1u) == 0u);
    u32 lim = limit ? limit : EP_WD_NIC_BAD_LIMIT;
    if (!st) return 0u;
    if (!down) {
        st->bad_streak = 0u;
        return 0u;
    }
    st->bad_streak++;
    if (st->bad_streak >= lim)
        return 2u;
    if (!skip_soft_restore) {
        st->soft_restores++;
        return 1u;
    }
    return 0u;
}

#endif /* TELEM */
#endif /* H7_EP_WD_GPU_H */
