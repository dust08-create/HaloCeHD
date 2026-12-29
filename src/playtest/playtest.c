// Included by playtest / dev (PLAYTEST) builds.
/* playtest.c - / design PT1: the C half of the playtest flavour (#included by occ.c with -DPLAYTEST only;
 * release and telem never compile it).
 *
 *   pt_frame      every frame, from gov_frame: frame / CPU busy / GPU time into a 1024-entry ring (3 u16 stores;
 *                   the only per-frame work of the flavour besides two flag tests in the asm).
 *   pt_state_fmt  on a bug snapshot, a crash, a checkpoint or a map load: the game-state part of state.txt
 *                   (map, BSP, difficulty, game time, player 0 position / facing / health, camera, lever levels,
 *                   the last ~10 s of frame times). The asm adds the header, mod settings, mod state and the event log.
 *
 * Every pointer read from the game goes through pt_ok (MmIsAddressValid, passed in by the asm): the formatter also
 * runs inside the crash filter, where the player chain may be garbage. */
#define PT_FT_N     1024u                 /* frame-time ring (power of 2): ~17 s at 60 fps, ~34 s at 30 */
#define PT_FT_SPAN  10000000u             /* state.txt lists the newest frames covering this many us */

u16 pt_ft[PT_FT_N][3];                    /* frame, CPU busy, GPU (10 us units, saturating) */
u32 pt_ft_n;                              /* frames recorded (index = n & (PT_FT_N - 1)) */

static inline u16 pt_u16(u32 us) { us /= 10u; return (u16)(us > 0xFFFFu ? 0xFFFFu : us); }
void pt_wd_try_auto_arm(void);
void pt_wd_mark_healthy(void);
void pt_frame(u32 frame_us, u32 cpu_us, u32 gpu_us)
{
    DEV_SCOPE();
    u16 *e = pt_ft[pt_ft_n & (PT_FT_N - 1u)];
    e[0] = pt_u16(frame_us); e[1] = pt_u16(cpu_us); e[2] = pt_u16(gpu_us);
    pt_ft_n++;
    pt_wd_try_auto_arm();
#if defined(PLAYTEST) && !defined(TELEM)
    if (pt_ft_n >= RL_HEALTHY_FRAMES && !kern_rb_settled) { kern_rb_mark_healthy(); pt_wd_mark_healthy(); }
#endif
}

/* ---- tiny text writer (bounded) ---- */
static char *pt_p, *pt_end;
typedef u8 (__attribute__((stdcall)) *pt_valid_fn)(const void *);
static pt_valid_fn pt_valid;

static int pt_ok(u32 a, u32 n)
{
    if (a < 0x10000u || a + n < a) return 0;
    if (!pt_valid) return 1;
    if (!pt_valid((const void *)a)) return 0;
    if (((a + n - 1u) ^ a) & ~0xFFFu) return pt_valid((const void *)(a + n - 1u)) != 0;
    return 1;
}
static void pc(char c) { if (pt_p < pt_end) *pt_p++ = c; }
static void ps(const char *s) { while (*s) pc(*s++); }
static void pd(u32 v) { char b[10]; int n = 0; do { b[n++] = (char)('0' + v % 10u); v /= 10u; } while (v); while (n) pc(b[--n]); }
static void pi(s32 v) { if (v < 0) { pc('-'); pd((u32)-v); } else pd((u32)v); }
static void px(u32 v) { int i; for (i = 28; i >= 0; i -= 4) { u32 d = (v >> i) & 15u; pc((char)(d < 10u ? '0' + d : 'A' + d - 10u)); } }
static void pf(float v)                   /* 3 decimals; nan / out of range marked */
{
    u32 ip, fp; float a;
    if (v != v) { ps("nan"); return; }
    if (v < 0.0f) { pc('-'); v = -v; }
    if (v > 4.0e6f) { ps("big"); return; }
    ip = (u32)(s32)v; a = (v - (float)(s32)ip) * 1000.0f + 0.5f; fp = (u32)(s32)a;   /* signed: SSE cvttss2si, no x87 */
    if (fp >= 1000u) { ip++; fp -= 1000u; }
    pd(ip); pc('.'); pc((char)('0' + fp / 100u)); pc((char)('0' + fp / 10u % 10u)); pc((char)('0' + fp % 10u));
}
static void p10(u32 v) { pd(v / 100u); pc('.'); pc((char)('0' + v / 10u % 10u)); }   /* 10 us units -> ms, 1 decimal */
static void nl(void) { pc('\r'); pc('\n'); }
static void pv3(u32 a) { const float *f = (const float *)a; if (!pt_ok(a, 12)) { ps("?"); return; } pf(f[0]); pc(' '); pf(f[1]); pc(' '); pf(f[2]); }
static u32 rd32(u32 a, u32 dflt) { return pt_ok(a, 4) ? *(const u32 *)a : dflt; }

static const char *const pt_lever_names[GL_N] = { "occ", "ltri", "rad", "rsv3", "dec", "res", "detail", "geaa" }   /* GL_SPEC retired */;
static const char *const pt_diff_names[4] = { "easy", "normal", "heroic", "legendary" };

/* player 0 chain: players_globals [0x2FAD20] -> handle -> players [0x2FAD28] datum -> unit handle ->
 * object table [0x2FC6AC] -> object data. Returns the unit object address or 0. */
static u32 pt_player0(u32 *ph, u32 *pu)
{
    u32 P = rd32(0x2FAD20u, 0), A = rd32(0x2FAD28u, 0), T = rd32(0x2FC6ACu, 0), h, pl, u, base;
    *ph = *pu = 0xFFFFFFFFu;
    if (!P || !A || !T) return 0;
    h = rd32(P + 4u, 0xFFFFFFFFu); *ph = h;
    if (h == 0xFFFFFFFFu) return 0;
    base = rd32(A + 0x34u, 0); if (!base) return 0;
    pl = base + (h & 0xFFFFu) * 0xD4u;
    if (!pt_ok(pl, 0x38) || *(const u16 *)pl != (u16)(h >> 16)) return 0;
    u = *(const u32 *)(pl + 0x34u); *pu = u;
    if (u == 0xFFFFFFFFu) return 0;
    base = rd32(T + 0x34u, 0); if (!base) return 0;
    if (!pt_ok(base + (u & 0xFFFFu) * 0xCu, 0xC)) return 0;
    base = *(const u32 *)(base + (u & 0xFFFFu) * 0xCu + 8u);
    return pt_ok(base, 0x200) ? base : 0;
}

/* -> bytes written at buf (no terminator). valid = MmIsAddressValid (stdcall) or 0. cdecl, called by the asm. */
u32 pt_state_fmt(char *buf, u32 max, pt_valid_fn valid)
{
    u32 i, gt, h, u, o, n, sum, k;
    pt_p = buf; pt_end = buf + max; pt_valid = valid;
    /* map */
    ps("map="); if (pt_ok(0x2DE9E4u, 32)) { const char *m = (const char *)0x2DE9E4u; for (i = 0; i < 31u && m[i] >= ' ' && m[i] < 127; i++) pc(m[i]); }
    ps(" type="); pd(*(const u16 *)0x2DEA24u);
    ps(" bsp="); pi(*(const s16 *)0x1F845Cu);
    i = rd32(0x27629Cu, 0); ps(" difficulty=");
    if (i && pt_ok(i + 0xEu, 2)) { n = *(const u16 *)(i + 0xEu); pd(n); if (n < 4u) { pc(' '); ps(pt_diff_names[n]); } } else ps("?");
    nl();
    /* game time */
    gt = rd32(0x2F8CA0u, 0);
    ps("game: ");
    if (gt && pt_ok(gt, 0x1C)) {
        const u8 *g = (const u8 *)gt;
        ps("initialized="); pd(g[0]); ps(" active="); pd(g[1]); ps(" paused="); pd(g[2]);
        ps(" ticks="); pd(*(const u32 *)(gt + 0xCu)); ps(" speed="); pf(*(const float *)(gt + 0x18u));
    } else ps("no game time");
    ps(" frame="); pd(rd32(0x1F8C70u, 0)); nl();
    /* player 0 */
    o = pt_player0(&h, &u);
    ps("player0: handle="); px(h); ps(" unit="); px(u);
    if (o) {
        ps("\r\n  pos="); pv3(o + 0xCu);
        ps("\r\n  forward="); pv3(o + 0x24u); ps(" aim="); pv3(o + 0x1ECu);
        ps("\r\n  health="); pf(*(const float *)(o + 0x90u)); ps(" shield="); pf(*(const float *)(o + 0x94u));
        ps(" vehicle="); px(*(const u32 *)(o + 0xCCu));
    } else ps(" (no unit)");
    i = rd32(0x276794u, 0);
    if (i && pt_ok(i + 0x1Cu, 8)) { ps("\r\n  yaw="); pf(*(const float *)(i + 0x1Cu)); ps(" pitch="); pf(*(const float *)(i + 0x20u)); ps(" (radians)"); }
    nl();
    ps("camera0: pos="); pv3(0x271550u); ps(" forward="); pv3(0x271570u); nl();
    /* adaptive-quality levers (gov.c) */
    ps("levers:");
    for (i = 0; i < GL_N; i++) { pc(' '); ps(pt_lever_names[i]); pc('='); pd(gov_lv[i]); }
    ps(" allow="); px(gov_allow); ps(" res_steps="); pd(gov_res_steps); nl();
    /* frame times, newest last */
    n = pt_ft_n < PT_FT_N ? pt_ft_n : PT_FT_N;
    for (k = 0, sum = 0; k < n && sum < PT_FT_SPAN / 10u; k++) sum += pt_ft[(pt_ft_n - 1u - k) & (PT_FT_N - 1u)][0];
    ps("frame times (last "); pd(k); ps(" frames, "); p10(sum); ps(" ms; ms: frame cpu gpu, oldest first):"); nl();
    for (i = k; i > 0; i--) {
        const u16 *e = pt_ft[(pt_ft_n - i) & (PT_FT_N - 1u)];
        p10(e[0]); pc(' '); p10(e[1]); pc(' '); p10(e[2]); nl();
    }
    /* #1367: RAM / OOM / sim64 release-equivalent telemetry for D:\bugs\NNNN\state.txt */
    {
        extern u32 g_ram_mb, g_sim64_oom_hit, g_sim64_raw_kb, g_sim64_dv_kb, g_sim64_est_rel_kb, g_sim64_peak_kb;
        extern u8 set_sim64;
        const mem_oom_fault_t *oom = mem_last_oom_fault();
        mem_elastic_stat_t es[8];
        u32 ec = mem_elastic_snapshot(es, 8u), fk = mem_arena_free_bytes() >> 10;
        ps("ram: mb="); pd(g_ram_mb); ps(" free_kb="); pd(fk);
        ps(" est_release_kb="); pd(g_sim64_est_rel_kb); ps(" raw_used_kb="); pd(g_sim64_raw_kb);
        ps(" dv_overhead_kb="); pd(g_sim64_dv_kb); ps(" peak_kb="); pd(g_sim64_peak_kb);
        ps(" sim64="); pd(set_sim64); ps(" sim64_oom="); pd(g_sim64_oom_hit);
        ps(" last_oom=cid:"); pd(oom ? oom->client_id : 0u);
        ps(",req:"); pd(oom ? oom->need_bytes : 0u);
        ps(",avail:"); pd(mem_arena_free_bytes()); nl();
        ps("pools:");
        for (i = 0u; i < ec; i++) { pc(' '); pd(es[i].client_id); pc('='); pd(es[i].granted_bytes >> 10); ps("k"); }
        nl();
    }
    return (u32)(pt_p - buf);
}

/* ---- #763 slice 2: the game's heartbeat for the kernel watchdog (dev and playtest; release compiles none of this) ----
 * wd_beat, once per Present from present_hook (31_present_pacing.asm; general registers only, so no occ_xsave): beat +1, the beating thread (fs:[0x28], the
 * KPCR's current thread) and the stage (loading screen or Bink movie = the long limit). The block is the kernel's H7HB (wd_hb_t in
 * oxos/kernel/src/diagnostics/wd_rb.h, beside Slice 1's H7RB, which this code never writes), data export WD_HB_ORDINAL (oxos_wd_hb). A kernel without it
 * (stock, Cerbios, an OXOS built without H720_WATCHDOG) leaves wd_blk 0 after one look and the call is a test.
 * A latched record is copied to wd_prev and the block unfrozen on the next beat: on a new start that is the last start's hang; within the same start it was a
 * stall the game came back from (record-only mode). wd_taken counts both. PC: `xbx peek wd_prev`, `xbx peek wd_blk` (the block's address). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#include "../../oxos/kernel/src/diagnostics/wd_rb.h"
volatile wd_hb_t *wd_blk; /* the kernel's block, 0 = none (or not looked yet: wd_st) */
wd_hb_t wd_prev;          /* the last record taken */
u32 wd_st, wd_taken;      /* 0 not looked, 1 no block, 2 block found; records taken */
void wd_beat(u32 loading)
{
    volatile wd_hb_t *h = wd_blk;
    u32 t;
#ifdef TELEM
    (void)loading; (void)h; (void)t;
    return; /* #763: dev owns H7HB petting via rl_ep_wd_tick() with GPU-stall gating + GAME stage (avoids Bink 12s override) */
#else
    if (!h) {
        if (wd_st) return;
        wd_st = 1;
        if (!g_oxos || !kx_has(WD_HB_ORDINAL)) return;
        h = (volatile wd_hb_t *)kx_export(WD_HB_ORDINAL);
        if (!h || h->magic != WD_HB_MAGIC || h->version != WD_HB_VERSION) return;
        wd_blk = h; wd_st = 2;
    }
    /* Bink movies present at 30 Hz and do not need the longer loading-screen limit. */
    if (loading && *(volatile const u8 *)0x2E3190 && *(volatile const u32 *)0x2E3198)
        loading = 0u;
    if (h->flags & WD_HB_F_LATCHED) wd_taken += WdHbTakePrevious(h, &wd_prev);
    __asm__ volatile("movl %%fs:0x28, %0" : "=r"(t));
    WdHbBeat(h, t, loading ? WD_HB_STAGE_LOAD : WD_HB_STAGE_GAME);
#endif
}

/* ---- #763: default-ON watchdog arming, live context registration, and playtest H7PK flush ---- */
#ifndef WD_RB_ORDINAL
#define WD_RB_ORDINAL 448u /* oxos_wd_rb data export */
#endif
u32 pt_wd_auto_arm = 1u; /* #763: default ON in dev/playtest (0 B release) */
u32 pt_wd_armed_done;  /* 1 once pt_wd_try_auto_arm() has armed live kernel blocks */
/* Returns bitmask: bit 0 (1u) = rb armed, bit 1 (2u) = hb armed. */
u32 pt_wd_arm(wd_rb_t *rb, volatile wd_hb_t *hb)
{
    u32 armed = 0u;
    if (!pt_wd_auto_arm)
        return 0u;
    if (rb && !(pt_wd_armed_done & 1u)) {
        wd_rb_boot_enter(rb, WD_FLAG_ARMED | WD_FLAG_PLAYTEST); /* warm relaunch default; no cold opt-in */
        armed |= 1u;
    }
    if (!(pt_wd_armed_done & 2u) && hb && hb->magic == WD_HB_MAGIC && hb->version == WD_HB_VERSION) {
        hb->mode = (wd_u8)(hb->mode | WD_HB_MODE_RECOVER);
        armed |= 2u;
    }
    return armed;
}
#if defined(PLAYTEST) && !defined(TELEM)
static void pt_wd_flush_and_register(void);
#endif
void pt_wd_try_auto_arm(void)
{
    wd_rb_t *rb = 0;
    volatile wd_hb_t *hb = wd_blk;
#if defined(PLAYTEST) && !defined(TELEM)
    pt_wd_flush_and_register();
#endif
    if (!pt_wd_auto_arm || (pt_wd_armed_done & 3u) == 3u || !g_oxos)
        return;
    if (kx_has(WD_RB_ORDINAL))
        rb = (wd_rb_t *)kx_export(WD_RB_ORDINAL);
    if (!hb && kx_has(WD_HB_ORDINAL))
        hb = (volatile wd_hb_t *)kx_export(WD_HB_ORDINAL);
    /* Latch done only once BOTH rb and hb are armed (avoids partial-arm latch;
     * on legacy kernels lacking hb export, rb stays armed without latching). */
    pt_wd_armed_done |= pt_wd_arm(rb, hb);
}
void pt_wd_mark_healthy(void)
{
    if (g_oxos && kx_has(WD_RB_ORDINAL))
        wd_rb_mark_healthy((wd_rb_t *)kx_export(WD_RB_ORDINAL));
}

/* File helpers for remaining playtest/telem ASM callers (64_playtest.asm / 62_telem.asm;
 * 0 B in release, replacing retired ptr_Nt* / f_open / f_read / f_write / f_close of 60_debug_tools.asm). */
u32 pt_fstatus;
void *pt_fopen_c(const char *path, u32 access, u32 disp, u32 opts, u32 attr)
{
    void *h = 0;
    s32 r = fx_open(path, fx_len(path), &h, access, disp, opts, attr);
    pt_fstatus = (u32)r;
    return r >= 0 ? h : 0;
}
u32 pt_fwrite_c(void *h, const void *buf, u32 len)
{
    struct fx_iosb io;
    s32 r;
    io.status = 0u;
    io.info = 0u;
    fx_busy++;
    r = ((fx_rw_t)kx_export(236))(h, 0, 0, 0, &io, (void *)buf, len, 0);
    fx_busy--;
    fx_note(r);
    return r >= 0 ? io.info : 0u;
}
u32 pt_fread_c(void *h, void *buf, u32 max)
{
    return fx_rd(h, buf, max);
}
void pt_fclose_c(void *h)
{
    if (h) fx_close(h);
}
#pragma GCC pop_options
