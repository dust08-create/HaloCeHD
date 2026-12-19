/* ep_wd.c - dev-only EP (MCPX DSP56300) watchdog heartbeat state machine (#763 Slice 1a).
 * Strictly TELEM-only: release and playtest compile this to nothing (0 bytes). */
#if defined(TELEM)
#include "ep_wd.h"

u32 ep_wd_en;          /* opt-in default 0 until Slice 1d hardware audio gate passes */
u32 ep_wd_dsp_live_en; /* opt-in live DSP SRAM upload gate (default 0) */
volatile u32 ep_wd_cohost_req; /* poke 1 to request one co-host splice attempt (default 0) */
u32 ep_wd_cohost_rc;   /* last splice attempt: 1 = spliced + ticking, 0 = refused / rolled back */
u32 ep_wd_cohost_live; /* 1 while a spliced co-host routine is resident in the EP overlay */
u32 ep_wd_cohost_stage; /* last ep_wd_cohost_splice() return code (0=unrun, 1..9) */
u32 ep_wd_cohost_site;  /* index into g_h7_epwd_cohost_sites[5] (default 0) */
u32 ep_wd_st;
u32 ep_wd_ac3_active;
u32 ep_wd_ac3_probed;
u32 ep_wd_ep_base = H7_EPWD_EP_BASE;
ep_wd_mmio_rd_fn ep_wd_mmio_rd;
ep_wd_mmio_wr_fn ep_wd_mmio_wr;
struct h7_epwd_mailbox g_h7_epwd_mb;
struct h7_epwd_status g_h7_epwd_stat;

static u32 ep_wd_reg_read(u32 addr)
{
    if (ep_wd_mmio_rd) return ep_wd_mmio_rd(addr);
    return *(volatile const u32 *)(__UINTPTR_TYPE__)addr;
}

static void ep_wd_reg_write(u32 addr, u32 val)
{
    if (ep_wd_mmio_wr) { ep_wd_mmio_wr(addr, val); return; }
    *(volatile u32 *)(__UINTPTR_TYPE__)addr = val;
}

void ep_wd_set_mmio_hooks(ep_wd_mmio_rd_fn rd, ep_wd_mmio_wr_fn wr)
{
    ep_wd_mmio_rd = rd;
    ep_wd_mmio_wr = wr;
}

static void ep_wd_barrier(void) { __asm__ volatile("" ::: "memory"); }

u32 ep_wd_crc32(const struct h7_epwd_mailbox *m)
{
    const u8 *p;
    u32 crc = 0xFFFFFFFFu, i, j;
    if (!m) return 0u;
    p = (const u8 *)m + 0x04u;
    for (i = 0u; i < 0x34u; i++) { /* bytes 0x04..0x37 */
        crc ^= (u32)p[i];
        for (j = 0u; j < 8u; j++)
            crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
    }
    return ~crc;
}

void ep_wd_seal(struct h7_epwd_mailbox *m)
{
    if (!m) return;
    m->magic = 0u;
    ep_wd_barrier();
    m->version = H7_EPWD_VERSION;
    m->reserved = 0u;
    m->crc32 = ep_wd_crc32(m);
    ep_wd_barrier();
    m->magic = H7_EPWD_MAGIC;
}

u32 ep_wd_valid(const struct h7_epwd_mailbox *m)
{
    if (!m) return 0u;
    if (m->magic != H7_EPWD_MAGIC || m->version != H7_EPWD_VERSION) return 0u;
    return m->crc32 == ep_wd_crc32(m);
}

u32 ep_wd_timed_out(u32 now_ms, u32 last_kick_ms, u32 timeout_ms)
{
    if (!timeout_ms) return 0u;
    return (u32)(now_ms - last_kick_ms) >= timeout_ms;
}

void ep_wd_init(struct h7_epwd_mailbox *m, u32 ac3_active, u32 now_ms)
{
    u32 i;
    u8 *b;
    if (!m) return;
    m->magic = 0u;
    ep_wd_barrier();
    b = (u8 *)m;
    for (i = 4u; i < (u32)sizeof(*m); i++) b[i] = 0u;
    if (ac3_active) {
        m->cmd = EPWD_CMD_DISARM;
        m->ep_state = EPWD_ST_AC3_SKIP;
        m->timeout_ms = 0u;
        ep_wd_st = EPWD_ST_AC3_SKIP;
        ep_wd_seal(m);
        return;
    }
    m->last_kick_ms = now_ms;
    if (ep_wd_en) {
        m->cmd = EPWD_CMD_ARM;
        m->ep_state = EPWD_ST_ARMED;
        m->timeout_ms = H7_EPWD_TIMEOUT_MS;
    } else {
        m->cmd = EPWD_CMD_DISARM;
        m->ep_state = EPWD_ST_IDLE;
        m->timeout_ms = 0u;
    }
    ep_wd_st = m->ep_state;
    ep_wd_seal(m);
}

void ep_wd_set_cmd(struct h7_epwd_mailbox *m, u32 cmd, u32 now_ms)
{
    if (!m) return;
    if (m->ep_state == EPWD_ST_AC3_SKIP) return; /* fail-closed when 5.1 AC3 is active */
    if (m->ep_state == EPWD_ST_FIRED && (cmd == EPWD_CMD_ARM || cmd == EPWD_CMD_PAUSE_LOAD)) return; /* preserve FIRED latch */
    if ((cmd == EPWD_CMD_ARM || cmd == EPWD_CMD_PAUSE_LOAD) && !ep_wd_en) return;
    m->magic = 0u;
    ep_wd_barrier();
    if (cmd == EPWD_CMD_ARM) {
        m->cmd = EPWD_CMD_ARM;
        m->ep_state = EPWD_ST_ARMED;
        m->timeout_ms = H7_EPWD_TIMEOUT_MS;
        m->last_kick_ms = now_ms;
    } else if (cmd == EPWD_CMD_PAUSE_LOAD) {
        m->cmd = EPWD_CMD_PAUSE_LOAD;
        m->ep_state = EPWD_ST_PAUSED;
        m->timeout_ms = H7_EPWD_LOAD_TIMEOUT_MS;
        m->last_kick_ms = now_ms;
    } else {
        m->cmd = EPWD_CMD_DISARM;
        m->ep_state = EPWD_ST_IDLE;
        m->timeout_ms = 0u;
    }
    ep_wd_st = m->ep_state;
    ep_wd_seal(m);
}

void ep_wd_pet_mb(struct h7_epwd_mailbox *m, u32 frame, u32 stage, u32 now_ms)
{
    if (!ep_wd_en || !m) return;
    if (m->ep_state == EPWD_ST_AC3_SKIP || m->cmd == EPWD_CMD_DISARM) return;
    m->magic = 0u;
    ep_wd_barrier();
    m->seq++;
    m->frame = frame;
    m->stage = stage;
    m->last_kick_ms = now_ms;
    ep_wd_seal(m);
    if (g_h7_epwd_stat.dsp_live_ok) {
        /* Co-host routine polls writable P-RAM P:$0172 (0xFE85A5C8); standalone
         * upload polls X:$0001. Kicking X:$0FC1 does not persist on Xbox silicon. */
        if (ep_wd_cohost_live) {
            ep_wd_reg_write(ep_wd_ep_base + H7_EPWD_EP_PMEM_OFF +
                            (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_HOST_SEQ) * 4u, m->seq);
        } else {
            ep_wd_reg_write(ep_wd_ep_base + H7_EPWD_EP_XMEM_OFF +
                            H7_EPWD_X_HOST_SEQ * 4u, m->seq);
        }
    }
}

void ep_wd_disarm_mb(struct h7_epwd_mailbox *m)
{
    if (!m) return;
    m->magic = 0u;
    ep_wd_barrier();
    m->cmd = EPWD_CMD_DISARM;
    if (m->ep_state != EPWD_ST_AC3_SKIP) m->ep_state = EPWD_ST_IDLE;
    m->timeout_ms = 0u;
    ep_wd_st = m->ep_state;
}

u32 ep_wd_boot_check(struct h7_epwd_mailbox *m, u32 ac3_active, u32 now_ms,
                     u32 *out_seq, u32 *out_frame, u32 *out_stage, u32 *out_ms)
{
    u32 fired = 0u;
    if (!m) return 0u;
    if (ep_wd_valid(m) && m->ep_state == EPWD_ST_FIRED) {
        if (out_seq) *out_seq = m->fired_seq;
        if (out_frame) *out_frame = m->fired_frame;
        if (out_stage) *out_stage = m->fired_stage;
        if (out_ms) *out_ms = m->fired_ms;
        fired = 1u;
    }
    ep_wd_cohost_live = 0u; /* fresh boot: no splice is resident yet this boot */
    ep_wd_init(m, ac3_active, now_ms); /* always fail closed to IDLE when disabled */
    return fired;
}

void ep_wd_pet(u32 frame, u32 stage, u32 now_ms)
{
    ep_wd_pet_mb(&g_h7_epwd_mb, frame, stage, now_ms);
}

void ep_wd_pause_load(u32 now_ms)
{
    if (!ep_wd_en) return;
    ep_wd_set_cmd(&g_h7_epwd_mb, EPWD_CMD_PAUSE_LOAD, now_ms);
    ep_wd_stat_sync(&g_h7_epwd_mb);
}

void ep_wd_resume_arm(u32 now_ms)
{
    if (g_h7_epwd_mb.ep_state == EPWD_ST_FIRED) return; /* preserve FIRED latch until boot_check */
    if (!ep_wd_cohost_live &&
        (ep_wd_ac3_active || g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP)) {
        ep_wd_init(&g_h7_epwd_mb, 1u, now_ms);
        g_h7_epwd_stat.ac3_skips++;
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(&g_h7_epwd_mb);
        return;
    }
    if (!ep_wd_en) return;
    ep_wd_set_cmd(&g_h7_epwd_mb, EPWD_CMD_ARM, now_ms);
    ep_wd_stat_sync(&g_h7_epwd_mb);
}

void ep_wd_set_ac3_active(u32 ac3_active, u32 now_ms)
{
    u32 norm = ac3_active ? 1u : 0u;
    ep_wd_ac3_active = norm;
    if (g_h7_epwd_mb.ep_state == EPWD_ST_FIRED) return; /* preserve FIRED latch until boot_check */
    if (norm && !ep_wd_cohost_live) { /* a live co-host coexists with 5.1 AC3 */
        if (g_h7_epwd_mb.ep_state != EPWD_ST_AC3_SKIP) {
            ep_wd_init(&g_h7_epwd_mb, 1u, now_ms);
            g_h7_epwd_stat.ac3_skips++;
            g_h7_epwd_stat.dsp_loaded = 0u;
            g_h7_epwd_stat.dsp_live_ok = 0u;
            ep_wd_stat_sync(&g_h7_epwd_mb);
        }
    } else if (!norm && g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP) {
        /* PR #1082 fix: leaving 5.1 AC3 re-arms through validated arm path when enabled */
        (void)ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, 0u, 0u, now_ms);
    }
}

void ep_wd_frame_tick(u32 frame, u32 stage, u32 ac3_active, u32 now_ms)
{
    u32 eff_ac3 = (ac3_active || ep_wd_ac3_active) ? 1u : 0u;
    if (g_h7_epwd_mb.ep_state == EPWD_ST_FIRED) return; /* preserve FIRED latch until boot_check */
    if (eff_ac3 && !ep_wd_cohost_live) { /* co-host splice is the AC3-safe path */
        if (g_h7_epwd_mb.ep_state != EPWD_ST_AC3_SKIP) {
            ep_wd_init(&g_h7_epwd_mb, 1u, now_ms);
            g_h7_epwd_stat.ac3_skips++;
            g_h7_epwd_stat.dsp_loaded = 0u;
            g_h7_epwd_stat.dsp_live_ok = 0u;
            ep_wd_stat_sync(&g_h7_epwd_mb);
        }
        return;
    }
    if (!ep_wd_en) return;
    if (g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP || g_h7_epwd_mb.ep_state == EPWD_ST_IDLE) {
        if (ep_wd_cohost_live)
            ep_wd_init(&g_h7_epwd_mb, 0u, now_ms); /* re-arm without clearing dsp_live_ok */
        else
            (void)ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, 0u, 0u, now_ms);
    }
    ep_wd_pet(frame, stage, now_ms);
    ep_wd_stat_sync(&g_h7_epwd_mb);
}

void ep_wd_stat_sync(const struct h7_epwd_mailbox *m)
{
    if (!m) return;
    g_h7_epwd_stat.state = m->ep_state;
    g_h7_epwd_stat.cmd = m->cmd;
    g_h7_epwd_stat.seq = m->seq;
    g_h7_epwd_stat.frame = m->frame;
    g_h7_epwd_stat.stage = m->stage;
    g_h7_epwd_stat.last_kick_ms = m->last_kick_ms;
    g_h7_epwd_stat.timeout_ms = m->timeout_ms;
    g_h7_epwd_stat.ep_ticks = m->ep_ticks;
}

u32 ep_wd_arm_with_dsp(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                       u32 ac3_active, u32 apu_busy_mask, u32 now_ms)
{
    if (!m) return 0u;
    if (m->ep_state == EPWD_ST_FIRED || ep_wd_st == EPWD_ST_FIRED) return 0u; /* preserve FIRED latch until boot_check */
    if (!ep_wd_dsp_check_ac3_safe(ac3_active, apu_busy_mask)) {
        ep_wd_init(m, 1u, now_ms);
        g_h7_epwd_stat.ac3_skips++;
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    if (!ep_wd_en) {
        ep_wd_init(m, 0u, now_ms);
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    if (!ep_wd_dsp_validate_ex(dsp, ep_wd_dsp_live_en)) {
        ep_wd_disarm_mb(m);
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    ep_wd_init(m, 0u, now_ms);
    g_h7_epwd_stat.dsp_loaded = 1u;
    g_h7_epwd_stat.dsp_live_ok = 0u; /* Slice 1c is validate-only; no APU SRAM uploader exists yet */
    ep_wd_stat_sync(m);
    return 1u;
}

/* Slice 1c: gated DSP validation skeleton (validate-only; no APU SRAM MMIO write).
 * Real MCPX APU EP SRAM upload + mailbox-poll DSP56300 program is deferred to Slice 1d
 * behind the owner 5.1 AC3 audio gate. Preserves EPWD_ST_FIRED latch unconditionally. */
u32 ep_wd_dsp_try_load(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                       u32 ac3_active, u32 apu_busy_mask, u32 now_ms)
{
    if (!m) return 0u;
    if (m->ep_state == EPWD_ST_FIRED || ep_wd_st == EPWD_ST_FIRED) return 0u; /* preserve FIRED latch until boot_check */
    if (!ep_wd_en || !ep_wd_dsp_live_en) return 0u;
    if (!ep_wd_dsp_check_ac3_safe(ac3_active, apu_busy_mask)) {
        ep_wd_init(m, 1u, now_ms);
        g_h7_epwd_stat.ac3_skips++;
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    if (!ep_wd_arm_with_dsp(m, dsp, ac3_active, apu_busy_mask, now_ms)) return 0u;
    g_h7_epwd_stat.dsp_validated++;
    ep_wd_stat_sync(m);
    return 1u;
}

u32 ep_wd_poll_timeout(struct h7_epwd_mailbox *m, u32 now_ms, u32 *out_reset_req)
{
    if (out_reset_req) *out_reset_req = 0u;
    if (!m || !ep_wd_en || !ep_wd_valid(m)) return 0u;
    if (m->ep_state != EPWD_ST_ARMED && m->ep_state != EPWD_ST_PAUSED) return 0u;
    if (!ep_wd_timed_out(now_ms, m->last_kick_ms, m->timeout_ms)) return 0u;
    m->magic = 0u;
    ep_wd_barrier();
    m->fired_seq = m->seq;
    m->fired_frame = m->frame;
    m->fired_stage = m->stage;
    m->fired_ms = now_ms;
    m->ep_state = EPWD_ST_FIRED;
    m->cmd = EPWD_CMD_DISARM;
    m->timeout_ms = 0u;
    ep_wd_st = EPWD_ST_FIRED;
    g_h7_epwd_stat.faults++;
    ep_wd_seal(m);
    ep_wd_stat_sync(m);
    if (out_reset_req) {
        *out_reset_req = 1u;
        g_h7_epwd_stat.self_resets++;
    }
    return 1u;
}

/* On-demand co-host splice trigger (#763): an operator pokes
 * ep_wd_cohost_req = 1 (debugger / dev knob); the next service tick with
 * ep_wd_en && ep_wd_dsp_live_en consumes it exactly once and records the
 * outcome in ep_wd_cohost_rc. With either gate off the poke stays pending
 * and nothing is attempted. The shipped g_h7_epwd_cohost_prog.flags == 0
 * makes the splice refuse (rc = 0, zero MMIO writes) until a listen-test
 * build flips H7_EPWD_DSP_FLAG_LIVE_OK, so no automatic live writes occur
 * on boot or on poke alone. Poll budget: the hook runs at overlay cadence,
 * not free-running, so allow many MMIO polls for P_EP_TICKS (P:$0174) to
 * advance; calibrate on hardware (e.g. with a short KeStallExecutionProcessor
 * window in the bring-up caller) at the audio gate. */
static void ep_wd_cohost_service(u32 now_ms)
{
    if (!ep_wd_cohost_req || !ep_wd_en || !ep_wd_dsp_live_en) return;
    ep_wd_cohost_req = 0u; /* one-shot: consume before attempting */
    if (ep_wd_cohost_site >= H7_EPWD_COHOST_SITE_COUNT) {
        ep_wd_cohost_stage = 1u; /* bad_args: site index out of range */
        ep_wd_cohost_rc = 0u;
        return;
    }
    ep_wd_cohost_rc = ep_wd_cohost_splice(&g_h7_epwd_mb,
                                          &g_h7_epwd_cohost_sites[ep_wd_cohost_site], 1u,
                                          &g_h7_epwd_cohost_prog, 0u, 250000u, now_ms);
}

/* Per-frame poll-before-pet helper (#763 PR #1082 R2): captures active timeout_ms
 * from mailbox state before polling so PAUSED uses 30 s and ARMED uses 5 s.
 * Only pets when the timeout poll did not fire. */
u32 ep_wd_service_tick(struct h7_epwd_mailbox *m, u32 frame, u32 stage, u32 ac3_active,
                       u32 now_ms, u32 *out_timeout_ms, u32 *out_reset_req)
{
    u32 to_ms;
    if (out_timeout_ms) *out_timeout_ms = 0u;
    if (out_reset_req) *out_reset_req = 0u;
    if (!m || !ep_wd_en) return 0u;
    ep_wd_cohost_service(now_ms); /* before poll/pet: splice re-inits the mailbox */
    to_ms = (m->ep_state == EPWD_ST_PAUSED) ? H7_EPWD_LOAD_TIMEOUT_MS : H7_EPWD_TIMEOUT_MS;
    if (ep_wd_poll_timeout(m, now_ms, out_reset_req)) {
        if (out_timeout_ms) *out_timeout_ms = to_ms;
        return 1u;
    }
    ep_wd_frame_tick(frame, stage, ac3_active, now_ms);
    return 0u;
}

/* Slice 1d real MCPX APU AC3 / EP-busy probe.
 * Strictly separate from the manual override (ep_wd_ac3_active): never reads it,
 * updates ep_wd_ac3_probed, and checks EP reset/run state rather than stale
 * EPSADDR/EPOFBASE0/EPOFCUR0 address registers. Partial reset (RST ^ DSPRST)
 * and running foreign microprogram (X_MAGIC != 'H7E') fail closed (return 1). */
u32 ep_wd_probe_ac3_active(void)
{
    u32 eprst, rst_bits, xmagic;
    if (!ep_wd_en && !ep_wd_mmio_rd) { ep_wd_ac3_probed = 0u; return 0u; }
    eprst = ep_wd_reg_read(ep_wd_ep_base + H7_EPWD_EP_RST_OFF);
    rst_bits = eprst & H7_EPWD_EPRST_RUN;
    if (rst_bits == H7_EPWD_EPRST_HALT) {
        ep_wd_ac3_probed = 0u; /* active-low: cleanly halted in reset */
        return 0u;
    }
    if (rst_bits != H7_EPWD_EPRST_RUN) {
        ep_wd_ac3_probed = 1u; /* partial reset (RST ^ DSPRST): fail closed */
        return 1u;
    }
    xmagic = ep_wd_reg_read(ep_wd_ep_base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_MAGIC * 4u);
    if (xmagic != H7_EPWD_X_MAGIC_VAL) {
        ep_wd_ac3_probed = 1u; /* foreign EP firmware (e.g. AC3) running */
        return 1u;
    }
    ep_wd_ac3_probed = 0u; /* our own watchdog microprogram is running */
    return 0u;
}

/* Slice 1d real MCPX APU EP SRAM MMIO uploader & starter.
 * Strictly gated behind ep_wd_en && ep_wd_dsp_live_en (both default 0).
 * Never touches EP SRAM if FIRED, AC3/EP busy, or DSP header validation fails.
 * Only sets dsp_live_ok = 1 and increments dsp_loads after observing EP tick progress. */
u32 ep_wd_dsp_upload_and_start(struct h7_epwd_mailbox *m, const struct h7_epwd_dsp_hdr *dsp,
                               u32 ac3_override, u32 now_ms, u32 max_tick_polls)
{
    u32 i, ticks = 0u, polls = max_tick_polls ? max_tick_polls : 1u;
    u32 base = ep_wd_ep_base;
    if (!m) return 0u;
    if (m->ep_state == EPWD_ST_FIRED || ep_wd_st == EPWD_ST_FIRED) return 0u;
    if (!ep_wd_en || !ep_wd_dsp_live_en) return 0u;
    if (ac3_override || ep_wd_ac3_active || ep_wd_probe_ac3_active()) {
        ep_wd_init(m, 1u, now_ms);
        g_h7_epwd_stat.ac3_skips++;
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    if (!ep_wd_dsp_validate_ex(dsp, ep_wd_dsp_live_en) ||
        !(dsp->flags & H7_EPWD_DSP_FLAG_LIVE_OK)) {
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    ep_wd_cohost_live = 0u; /* standalone upload replaces any co-host splice */
    /* Halt EP cleanly (active-low: 0) before writing P-RAM and X-RAM mailbox scratch. */
    ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, H7_EPWD_EPRST_HALT);
    for (i = 0u; i < dsp->word_count; i++)
        ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + i * 4u, dsp->words[i] & 0x00FFFFFFu);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_MAGIC * 4u, H7_EPWD_X_MAGIC_VAL);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_HOST_SEQ * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_LAST_SEQ * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_EP_TICKS * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_COUNTDOWN * 4u, H7_EPWD_DEFAULT_TIMEOUT_ITERS);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_TIMEOUT_ITERS * 4u, H7_EPWD_DEFAULT_TIMEOUT_ITERS);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_FAULT_FLAG * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_FAULT_SEQ * 4u, 0u);
    /* Release EP reset (active-low: RST | DSPRST = 3) and verify heartbeat tick progress. */
    ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, H7_EPWD_EPRST_RUN);
    for (i = 0u; i < polls; i++) {
        ticks = ep_wd_reg_read(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_EP_TICKS * 4u);
        if (ticks != 0u) break;
    }
    if (ticks == 0u) {
        ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, H7_EPWD_EPRST_HALT);
        ep_wd_disarm_mb(m);
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    ep_wd_init(m, 0u, now_ms);
    m->ep_ticks = ticks;
    ep_wd_seal(m);
    g_h7_epwd_stat.dsp_loaded = 1u;
    g_h7_epwd_stat.dsp_live_ok = 1u;
    g_h7_epwd_stat.dsp_validated++;
    g_h7_epwd_stat.dsp_loads++;
    ep_wd_stat_sync(m);
    return 1u;
}

/* Slice 2b PR A (#763): read-only co-host cave / overlay fingerprint helpers.
 * Pure functions over caller-supplied word arrays: zero EP MMIO reads or
 * writes here, so ep_wd_dsp_live_en and the audio gate are untouched. */

/* Returns 1 only when the P cave is 82/82 zero and the X cave is 64/64 zero,
 * both after 24-bit masking, except that X word 0 may already hold
 * H7_EPWD_X_MAGIC_VAL (mailbox magic pre-written). Any other non-zero word
 * (including live mailbox state) fails closed. *out_nonzero, when given,
 * receives the count of offending words (the accepted magic is not counted);
 * NULL arrays fail with the full cave size reported. */
u32 ep_wd_verify_zero_caves(const u32 *p_cave, const u32 *x_cave, u32 *out_nonzero)
{
    u32 i, bad = 0u;
    if (!p_cave || !x_cave) {
        if (out_nonzero) *out_nonzero = H7_EPWD_COHOST_P_WORDS + H7_EPWD_COHOST_X_WORDS;
        return 0u;
    }
    for (i = 0u; i < H7_EPWD_COHOST_P_WORDS; i++)
        if (p_cave[i] & H7_EPWD_COHOST_WORD_MASK) bad++;
    for (i = 0u; i < H7_EPWD_COHOST_X_WORDS; i++) {
        u32 w = x_cave[i] & H7_EPWD_COHOST_WORD_MASK;
        if (w && !(i == H7_EPWD_COHOST_X_MAILBOX_OFF && w == H7_EPWD_X_MAGIC_VAL)) bad++;
    }
    if (out_nonzero) *out_nonzero = bad;
    return bad == 0u;
}

static u32 ep_wd_crc32_word(u32 crc, u32 w)
{
    u32 b, j;
    w &= H7_EPWD_COHOST_WORD_MASK;
    for (b = 0u; b < 4u; b++) { /* little-endian: bits 7:0, 15:8, 23:16, then 0 */
        crc ^= (w >> (b * 8u)) & 0xFFu;
        for (j = 0u; j < 8u; j++)
            crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
    }
    return crc;
}

static u32 ep_wd_in_range(u32 i, u32 base, u32 len)
{
    return i >= base && i - base < len; /* overflow-safe for any base/len */
}

/* IEEE 802.3 CRC-32 (poly 0xEDB88320) over all H7_EPWD_COHOST_PRAM_WORDS
 * P-RAM words in address order, skipping [cave_base, cave_base+cave_words)
 * and [hook_word_off, hook_word_off+orig_word_len) entirely (skipped words
 * feed nothing, so cave/hook contents cannot change the fingerprint).
 * Byte order per word: 24-bit masked, fed little-endian as 4 bytes
 * (bits 7:0, 15:8, 23:16, 0), matching ep_wd_dsp_words_crc32(). Ranges may
 * overlap and are clipped to the P-RAM span. NULL pram returns 0. */
u32 ep_wd_crc32_pram_excl(const u32 *pram, u32 cave_base, u32 cave_words,
                          u32 hook_word_off, u32 orig_word_len)
{
    u32 crc = 0xFFFFFFFFu, i;
    if (!pram) return 0u;
    for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++) {
        if (ep_wd_in_range(i, cave_base, cave_words)) continue;
        if (ep_wd_in_range(i, hook_word_off, orig_word_len)) continue;
        crc = ep_wd_crc32_word(crc, pram[i]);
    }
    return ~crc;
}

/* IEEE 802.3 CRC-32 (poly 0xEDB88320) over P-RAM span [span_base,
 * span_base+span_words), skipping [hook_word_off, hook_word_off+orig_word_len).
 * Clipped to H7_EPWD_COHOST_PRAM_WORDS. Same 4B-LE word order as
 * ep_wd_crc32_pram_excl() / ep_wd_dsp_words_crc32(). */
u32 ep_wd_crc32_pram_span(const u32 *pram, u32 span_base, u32 span_words,
                          u32 hook_word_off, u32 orig_word_len)
{
    u32 crc = 0xFFFFFFFFu, i, end;
    if (!pram || !span_words || span_base >= H7_EPWD_COHOST_PRAM_WORDS) return 0u;
    end = H7_EPWD_COHOST_PRAM_WORDS - span_base;
    if (span_words < end) end = span_words;
    end += span_base;
    for (i = span_base; i < end; i++) {
        if (ep_wd_in_range(i, hook_word_off, orig_word_len)) continue;
        crc = ep_wd_crc32_word(crc, pram[i]);
    }
    return ~crc;
}

/* Fail-closed overlay identification: returns the first descriptor whose
 * fingerprint matches, or NULL (unknown overlay, non-zero cave, malformed
 * or unpopulated descriptor, NULL input) with zero writes. A descriptor is
 * only considered when overlay_id is Stereo/5.1, crc32_expected is non-zero,
 * the 1- or 2-word hook lies inside P-RAM outside the co-host cave, the
 * immutable kernel-span CRC excluding hook matches, and the displaced original hook
 * words match orig_crc32. */
const struct h7_epwd_cohost_desc *ep_wd_fingerprint_overlay(
    const u32 *pram, const u32 *x_cave,
    const struct h7_epwd_cohost_desc *descs, u32 desc_count)
{
    u32 i, k;
    if (!pram || !x_cave || !descs || !desc_count) return NULL;
    if (!ep_wd_verify_zero_caves(pram + H7_EPWD_COHOST_P_BASE, x_cave, NULL))
        return NULL;
    for (i = 0u; i < desc_count; i++) {
        const struct h7_epwd_cohost_desc *d = &descs[i];
        u32 crc = 0xFFFFFFFFu;
        if (d->overlay_id != H7_EPWD_OVERLAY_STEREO &&
            d->overlay_id != H7_EPWD_OVERLAY_AC3_51) continue;
        if (!d->crc32_expected) continue; /* unpopulated: never matches */
        if (d->orig_word_len < 1u || d->orig_word_len > 2u) continue;
        if ((u32)d->hook_word_off + d->orig_word_len > H7_EPWD_COHOST_PRAM_WORDS)
            continue;
        if (ep_wd_in_range(d->hook_word_off, H7_EPWD_COHOST_P_BASE,
                           H7_EPWD_COHOST_P_WORDS) ||
            ep_wd_in_range((u32)d->hook_word_off + d->orig_word_len - 1u,
                           H7_EPWD_COHOST_P_BASE, H7_EPWD_COHOST_P_WORDS))
            continue; /* hook must not sit inside the cave it jumps to */
        if (ep_wd_crc32_pram_span(pram, H7_EPWD_COHOST_KERN_BASE,
                                  H7_EPWD_COHOST_KERN_WORDS, d->hook_word_off,
                                  d->orig_word_len) != d->crc32_expected)
            continue;
        for (k = 0u; k < d->orig_word_len; k++)
            crc = ep_wd_crc32_word(crc, pram[d->hook_word_off + k]);
        if (~crc != d->orig_crc32) continue;
        return d;
    }
    return NULL;
}

/* Slice 2b PR C + task-274/279 (#763): lock-free atomic co-host splice + P_EP_TICKS verify + rollback.
 * Strictly gated behind ep_wd_en && ep_wd_dsp_live_en (both default 0).
 * Per re/ep/ep_map.md, EPRST=0->3 re-runs the EP boot ROM and overwrites P:$0000..$07FF
 * from scratch, wiping the cave and hook. Instead, write the dead zero cave while the
 * EP runs, issue a PCI read-back flush fence, and commit a single aligned 32-bit jump
 * word (orig_word_len == 1 only). Rollback restores orig_w[0], fences with a read-back,
 * then zeroes P:$012E..$017F without ever touching EPRST. */
static u32 s_epwd_cohost_pram[H7_EPWD_COHOST_PRAM_WORDS];

u32 ep_wd_cohost_splice(struct h7_epwd_mailbox *m,
                        const struct h7_epwd_cohost_desc *descs, u32 desc_count,
                        const struct h7_epwd_dsp_hdr *prog,
                        u32 timeout_iters, u32 max_tick_polls, u32 now_ms)
{
    u32 x_cave[H7_EPWD_COHOST_X_WORDS];
    u32 orig_w[2] = { 0u, 0u };
    const struct h7_epwd_cohost_desc *d;
    u32 base = ep_wd_ep_base;
    u32 eprst, i, ticks = 0u;
    u32 polls = max_tick_polls ? max_tick_polls : 1u;
    u32 to_iters = timeout_iters ? timeout_iters : H7_EPWD_DEFAULT_TIMEOUT_ITERS;
    u32 ret_target, jmp_word;

    if (!m || !descs || !desc_count || !prog) { ep_wd_cohost_stage = 1u; return 0u; }
    if (m->ep_state == EPWD_ST_FIRED || ep_wd_st == EPWD_ST_FIRED) { ep_wd_cohost_stage = 2u; return 0u; }
    if (!ep_wd_en || !ep_wd_dsp_live_en) { ep_wd_cohost_stage = 3u; return 0u; }
    if (!ep_wd_dsp_validate_ex(prog, ep_wd_dsp_live_en) ||
        !(prog->flags & H7_EPWD_DSP_FLAG_LIVE_OK)) { ep_wd_cohost_stage = 4u; return 0u; }
    if (prog->word_count != H7_EPWD_COHOST_PROG_WORDS ||
        prog->words[H7_EPWD_COHOST_RET_JMP_OFF] != 0x0AF080u) {
        ep_wd_cohost_stage = 4u;
        return 0u;
    }

    /* Pre-flight (read-only): require EPRST == 3 (running), zero caves, overlay match. */
    eprst = ep_wd_reg_read(base + H7_EPWD_EP_RST_OFF);
    if ((eprst & H7_EPWD_EPRST_RUN) != H7_EPWD_EPRST_RUN) { ep_wd_cohost_stage = 5u; return 0u; }
    for (i = 0u; i < H7_EPWD_COHOST_PRAM_WORDS; i++)
        s_epwd_cohost_pram[i] = ep_wd_reg_read(base + H7_EPWD_EP_PMEM_OFF + i * 4u);
    for (i = 0u; i < H7_EPWD_COHOST_X_WORDS; i++)
        x_cave[i] = ep_wd_reg_read(base + H7_EPWD_EP_XMEM_OFF + (H7_EPWD_COHOST_X_BASE + i) * 4u);
    if (!ep_wd_verify_zero_caves(s_epwd_cohost_pram + H7_EPWD_COHOST_P_BASE, x_cave, NULL)) {
        ep_wd_cohost_stage = 6u;
        return 0u;
    }
    d = ep_wd_fingerprint_overlay(s_epwd_cohost_pram, x_cave, descs, desc_count);
    if (!d) { ep_wd_cohost_stage = 7u; return 0u; }
    for (i = 0u; i < d->orig_word_len; i++)
        orig_w[i] = s_epwd_cohost_pram[d->hook_word_off + i];

    /* Lock-free path requires a single aligned 32-bit hook word (orig_word_len == 1). */
    if (d->orig_word_len != 1u) {
        ep_wd_cohost_stage = 1u;
        return 0u;
    }

    /* Ensure code + displaced orig + 2w return jmp fits before PDATA_BASE (P:$0171). */
    if (H7_EPWD_COHOST_RET_JMP_OFF + d->orig_word_len + 2u > H7_EPWD_COHOST_PCODE_WORDS) {
        ep_wd_cohost_stage = 1u;
        return 0u;
    }

    /* Lock-free splice (zero EPRST toggle): write P-RAM mailbox (P:$0171..$017F) +
     * dead zero P cave while EP is running, PCI read-back fence, then commit hook word. */
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_MAGIC) * 4u, H7_EPWD_X_MAGIC_VAL);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_HOST_SEQ) * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_LAST_SEQ) * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_EP_TICKS) * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_COUNTDOWN) * 4u, to_iters);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_TIMEOUT_ITERS) * 4u, to_iters);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_FLAG) * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_FAULT_SEQ) * 4u, 0u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_COHOST_X_OVERLAY_OFF) * 4u, d->overlay_id);

    /* Write prog[0..60] to P:$012E..$016A, replay displaced orig_w[0], then emit jmp >hook+1. */
    ret_target = ((u32)d->hook_word_off + d->orig_word_len) & H7_EPWD_COHOST_WORD_MASK;
    for (i = 0u; i < H7_EPWD_COHOST_RET_JMP_OFF; i++)
        ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + i) * 4u, prog->words[i] & H7_EPWD_COHOST_WORD_MASK);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF) * 4u, orig_w[0] & H7_EPWD_COHOST_WORD_MASK);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 1u) * 4u, 0x0AF080u);
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + 2u) * 4u, ret_target);

    /* PCI flush fence: ensure cave + return-jmp writes land before exposing hook jump. */
    (void)ep_wd_reg_read(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + H7_EPWD_COHOST_RET_JMP_OFF + d->orig_word_len + 1u) * 4u);

    jmp_word = 0x0C0000u | (H7_EPWD_COHOST_P_BASE & 0x0FFFu); /* 1-word jmp $012E */
    ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + d->hook_word_off * 4u, jmp_word);

    /* Verify P_EP_TICKS (P:$0174) advances; lock-free rollback cleanly if stalled. */
    for (i = 0u; i < polls; i++) {
        ticks = ep_wd_reg_read(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_PDATA_BASE + H7_EPWD_X_EP_TICKS) * 4u);
        if (ticks != 0u) break;
    }
    if (ticks == 0u) {
        /* Restore orig_w[0] first, PCI read-back fence, then zero P:$012E..$017F (no EPRST). */
        ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + d->hook_word_off * 4u, orig_w[0] & H7_EPWD_COHOST_WORD_MASK);
        (void)ep_wd_reg_read(base + H7_EPWD_EP_PMEM_OFF + d->hook_word_off * 4u);
        for (i = 0u; i < H7_EPWD_COHOST_P_WORDS; i++)
            ep_wd_reg_write(base + H7_EPWD_EP_PMEM_OFF + (H7_EPWD_COHOST_P_BASE + i) * 4u, 0u);
        ep_wd_cohost_live = 0u;
        ep_wd_disarm_mb(m);
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        ep_wd_cohost_stage = 8u; /* stalled_rollback */
        return 0u;
    }

    ep_wd_init(m, 0u, now_ms);
    m->ep_ticks = ticks;
    ep_wd_seal(m);
    ep_wd_cohost_live = 1u; /* pet_mb now kicks writable P-RAM P_HOST_SEQ (P:$0172) */
    g_h7_epwd_stat.dsp_loaded = 1u;
    g_h7_epwd_stat.dsp_live_ok = 1u;
    g_h7_epwd_stat.dsp_validated++;
    g_h7_epwd_stat.dsp_loads++;
    ep_wd_stat_sync(m);
    ep_wd_cohost_stage = 9u; /* ok */
    return 1u;
}

u32 ep_wd_harvest_fault(u32 *out_flag, u32 *out_seq, u32 *out_ticks)
{
    u32 base = ep_wd_ep_base + H7_EPWD_EP_PMEM_OFF + H7_EPWD_COHOST_PDATA_BASE * 4u;
    if (!ep_wd_cohost_live) return 0u;
    if ((ep_wd_reg_read(base + H7_EPWD_X_MAGIC * 4u) & H7_EPWD_COHOST_WORD_MASK) != H7_EPWD_X_MAGIC_VAL)
        return 0u;
    if (out_flag) *out_flag = ep_wd_reg_read(base + H7_EPWD_X_FAULT_FLAG * 4u) & H7_EPWD_COHOST_WORD_MASK;
    if (out_seq) *out_seq = ep_wd_reg_read(base + H7_EPWD_X_FAULT_SEQ * 4u) & H7_EPWD_COHOST_WORD_MASK;
    if (out_ticks) *out_ticks = ep_wd_reg_read(base + H7_EPWD_X_EP_TICKS * 4u) & H7_EPWD_COHOST_WORD_MASK;
    return 1u;
}

#endif /* TELEM */
