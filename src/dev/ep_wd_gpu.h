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

#endif /* TELEM */
#endif /* H7_EP_WD_GPU_H */
