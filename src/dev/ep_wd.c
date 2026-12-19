/* ep_wd.c - dev-only EP (MCPX DSP56300) watchdog heartbeat state machine (#763 Slice 1a).
 * Strictly TELEM-only: release and playtest compile this to nothing (0 bytes). */
#if defined(TELEM)
#include "ep_wd.h"

u32 ep_wd_en;          /* opt-in default 0 until Slice 1d hardware audio gate passes */
u32 ep_wd_dsp_live_en; /* opt-in live DSP SRAM upload gate (default 0) */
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
    return *(volatile const u32 *)(unsigned long)addr;
}

static void ep_wd_reg_write(u32 addr, u32 val)
{
    if (ep_wd_mmio_wr) { ep_wd_mmio_wr(addr, val); return; }
    *(volatile u32 *)(unsigned long)addr = val;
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
    if (g_h7_epwd_stat.dsp_live_ok)
        ep_wd_reg_write(ep_wd_ep_base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_HOST_SEQ * 4u, m->seq);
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
    if (ep_wd_ac3_active || g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP) {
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
    if (norm) {
        if (g_h7_epwd_mb.ep_state != EPWD_ST_AC3_SKIP) {
            ep_wd_init(&g_h7_epwd_mb, 1u, now_ms);
            g_h7_epwd_stat.ac3_skips++;
            g_h7_epwd_stat.dsp_loaded = 0u;
            g_h7_epwd_stat.dsp_live_ok = 0u;
            ep_wd_stat_sync(&g_h7_epwd_mb);
        }
    } else if (g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP) {
        /* PR #1082 fix: leaving 5.1 AC3 re-arms through validated arm path when enabled */
        (void)ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, 0u, 0u, now_ms);
    }
}

void ep_wd_frame_tick(u32 frame, u32 stage, u32 ac3_active, u32 now_ms)
{
    u32 eff_ac3 = (ac3_active || ep_wd_ac3_active) ? 1u : 0u;
    if (g_h7_epwd_mb.ep_state == EPWD_ST_FIRED) return; /* preserve FIRED latch until boot_check */
    if (eff_ac3) {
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
    if (g_h7_epwd_mb.ep_state == EPWD_ST_AC3_SKIP || g_h7_epwd_mb.ep_state == EPWD_ST_IDLE)
        (void)ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, 0u, 0u, now_ms);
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
    rst_bits = eprst & (H7_EPWD_EPRST_RST | H7_EPWD_EPRST_DSPRST);
    if (rst_bits == (H7_EPWD_EPRST_RST | H7_EPWD_EPRST_DSPRST)) {
        ep_wd_ac3_probed = 0u; /* cleanly halted in reset */
        return 0u;
    }
    if (rst_bits != 0u) {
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
        ep_wd_disarm_mb(m);
        g_h7_epwd_stat.dsp_loaded = 0u;
        g_h7_epwd_stat.dsp_live_ok = 0u;
        ep_wd_stat_sync(m);
        return 0u;
    }
    /* Halt EP cleanly before writing P-RAM and X-RAM mailbox scratch. */
    ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, H7_EPWD_EPRST_RST | H7_EPWD_EPRST_DSPRST);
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
    /* Release EP reset and verify heartbeat tick progress before claiming live OK. */
    ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, 0u);
    for (i = 0u; i < polls; i++) {
        ticks = ep_wd_reg_read(base + H7_EPWD_EP_XMEM_OFF + H7_EPWD_X_EP_TICKS * 4u);
        if (ticks != 0u) break;
    }
    if (ticks == 0u) {
        ep_wd_reg_write(base + H7_EPWD_EP_RST_OFF, H7_EPWD_EPRST_RST | H7_EPWD_EPRST_DSPRST);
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

#endif /* TELEM */
