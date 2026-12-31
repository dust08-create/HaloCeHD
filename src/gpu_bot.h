/* gpu_bot.h - #1198 bounded idle-GPU recovery for D3D_BlockOnTime (0x00188384).
 * Included inside src/frame_waits.c (#pragma GCC target("no-sse,no-mmx"), optimize("Os"))
 * and compiled standalone by tools/hosttest/gpu_bot_test.go. */
#ifndef H7_GPU_BOT_H
#define H7_GPU_BOT_H

#define BOT_POLL_US  5000u  /* throttle NV2A MMIO checks to once per 5 ms: 0 MMIO on normal waits */
#define BOT_KICK_US  15000u /* 15 ms continuous PUT==GET && PGRAPH_STATUS==0 -> KickOff */
#define BOT_BREAK_US 30000u /* 30 ms continuous idle post-kick -> break deadlock */

typedef struct {
    u32 idle_t0;
    u8  active;
    u8  kicked;
} bot_watch_t;

typedef u32  (*bot_now_fn)(void);
typedef void (*bot_mmio_fn)(u32 *put, u32 *get, u32 *pg);
typedef void (*bot_kick_fn)(void);

/* Returns: 0 = keep waiting, 1 = KickOff (unkicked fence), 2 = break hang.
 * Busy GPU (PUT != GET or PGRAPH_STATUS != 0) resets active=0 on every poll:
 * zero false kicks on heavy frames. */
static u32 bot_watch_step(u32 now_tsc, u32 tsc_per_us, u32 put, u32 get, u32 pg_stat, bot_watch_t *w)
{
    u32 idle_us;
    if ((((put ^ get) & 0x0FFFFFFFu) | pg_stat) != 0u) {
        w->active = 0u;
        w->kicked = 0u;
        return 0u;
    }
    if (!w->active) {
        w->active = 1u;
        w->idle_t0 = now_tsc;
        return 0u;
    }
    idle_us = (now_tsc - w->idle_t0) / (tsc_per_us | 1u);
    if (!w->kicked && idle_us >= BOT_KICK_US) {
        w->kicked = 1u;
        return 1u;
    }
    if (w->kicked && idle_us >= BOT_BREAK_US) return 2u;
    return 0u;
}

/* Shared spin core (live 0x188384 hook, hosttest, and TELEM drill):
 * reads only TSC during normal waits and throttles NV2A MMIO polling to once every BOT_POLL_US
 * (5 ms) so active GPU rendering suffers zero bus contention.
 * Returns 0 on normal fence completion, 1 if broken out of an idle-GPU hang. */
static u32 bot_spin_loop(const volatile u32 *ref_ptr, u32 cur_time, u32 diff_target,
                         u32 tsc_per_us, bot_now_fn now_fn, bot_mmio_fn mmio_fn, bot_kick_fn kick_fn)
{
    bot_watch_t w;
    u32 tpu = tsc_per_us | 1u;
    u32 poll_cyc = BOT_POLL_US * tpu;
    u32 last_poll = now_fn();
    w.idle_t0 = 0u;
    w.active = 0u;
    w.kicked = 0u;
    for (;;) {
        u32 now, put = 0u, get = 0u, pg = 0u, act;
        if (diff_target >= cur_time - *ref_ptr) return 0u;
        now = now_fn();
        if (now - last_poll < poll_cyc) continue;
        last_poll = now;
        mmio_fn(&put, &get, &pg);
        act = bot_watch_step(now, tpu, put, get, pg, &w);
        if (act == 1u) {
            kick_fn();
        } else if (act == 2u) {
            return 1u;
        }
    }
}

#endif /* H7_GPU_BOT_H */
