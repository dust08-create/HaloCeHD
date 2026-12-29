/* crumb.c - breadcrumb ring, crash-record CRC/seal, and H7PK playtest packet
 * (#987 S2/S3/PR1/PR2, TELEM || PLAYTEST only -> 0 bytes in release).
 * occ.c includes this file in the dev/playtest TU (u8/u16/u32/u64 already
 * provided) before dev/rl.c. */
#if defined(TELEM) || defined(PLAYTEST)
#include "crash_rec.h"

struct h7_crumb g_h7_crumbs[H7_CRUMB_N];
volatile u32 g_h7_crumb_head;
struct h7_crash_record g_h7_crash_record;
struct h7_crash_packet g_h7_crash_packet;
struct h7_crash_ui_state g_h7_crash_ui;

static u32 h7_crc32_slice(const u8 *p, u32 start, u32 end)
{
    u32 crc = 0xFFFFFFFFu, i;
    int bit;
    for (i = start; i < end; i++) {
        crc ^= p[i];
        for (bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

void h7_crumb_push(u32 ms, u16 stage, u16 flags, u32 arg0, u32 arg1)
{
    struct h7_crumb *c = &g_h7_crumbs[g_h7_crumb_head & (H7_CRUMB_N - 1u)];
    c->ms = ms;
    c->stage = stage;
    c->flags = flags;
    c->arg0 = arg0;
    c->arg1 = arg1;
    __asm__ volatile("" ::: "memory");   /* slot complete before publish */
    g_h7_crumb_head++;
}

void h7_crumb_snapshot(struct h7_crumb out[H7_CRUMB_N])
{
    u32 head = g_h7_crumb_head, n = head < H7_CRUMB_N ? head : H7_CRUMB_N, i;
    __asm__ volatile("" ::: "memory");
    for (i = 0; i < H7_CRUMB_N; i++) {
        if (i < n)
            out[i] = g_h7_crumbs[(head - n + i) & (H7_CRUMB_N - 1u)];
        else
            out[i].ms = out[i].stage = out[i].flags = out[i].arg0 = out[i].arg1 = 0;
    }
}

u32 h7_crash_crc32(const struct h7_crash_record *r)
{
    if (!r)
        return 0;
    return h7_crc32_slice((const u8 *)r, 0x010u, H7_CRASH_SIZE);
}

void h7_crash_set_stack(struct h7_crash_record *r, const u32 *sp, u32 n)
{
    u32 i;
    if (!r)
        return;
    if (!sp || n > 64u)
        n = sp ? 64u : 0u;
    r->stack_valid_mask = n == 64u ? ~(u64)0 : (((u64)1 << n) - 1u);
    for (i = 0; i < 64u; i++)
        r->stack[i] = i < n ? sp[i] : 0u;
}

void h7_crash_seal(struct h7_crash_record *r)
{
    u32 i;
    if (!r)
        return;
    r->magic = 0;                        /* never valid while being filled */
    __asm__ volatile("" ::: "memory");
    h7_crumb_snapshot(r->crumbs);
    r->telem[H7_TELEM_CRUMB_HEAD] = g_h7_crumb_head;
    r->pad0 = 0;
    for (i = 0; i < 73u; i++)
        r->reserved[i] = 0;
    r->version = H7_CRASH_VERSION;
    r->size = H7_CRASH_SIZE;
    r->crc32 = h7_crash_crc32(r);
    __asm__ volatile("" ::: "memory");   /* body + crc complete before magic */
    r->magic = H7_CRASH_MAGIC;
}

u32 h7_crash_ext_crc32(const struct h7_crash_ext *e)
{
    if (!e)
        return 0;
    return h7_crc32_slice((const u8 *)e, 0x010u, H7_PKT_EXT_SIZE);
}

u32 h7_crash_report_id(const struct h7_crash_packet *p)
{
    if (!p)
        return 0;
    return p->rec.crc32 ^ p->ext.ext_crc32 ^ (p->rec.boot_id * 0x9E3779B1u);
}

void h7_crash_packet_seal(struct h7_crash_packet *p)
{
    u32 i;
    if (!p)
        return;
    p->ext.ext_magic = 0;
    __asm__ volatile("" ::: "memory");
    h7_crash_seal(&p->rec);
    for (i = 0; i < 16u; i++)
        p->ext.build_tag[i] = p->rec.build_tag[i];
    for (i = 0; i < 72u; i++)
        p->ext.ext_reserved[i] = 0;
    p->ext.ext_version = H7_PKT_EXT_VERSION;
    p->ext.ext_size = H7_PKT_EXT_SIZE;
    p->ext.ext_crc32 = h7_crash_ext_crc32(&p->ext);
    p->ext.report_id = h7_crash_report_id(p);
    __asm__ volatile("" ::: "memory");
    p->ext.ext_magic = H7_PKT_EXT_MAGIC;
}

int h7_crash_packet_valid(const struct h7_crash_packet *p)
{
    u32 i;
    if (!p)
        return 0;
    if (p->rec.magic != H7_CRASH_MAGIC || p->rec.version != H7_CRASH_VERSION || p->rec.size != H7_CRASH_SIZE)
        return 0;
    if (h7_crash_crc32(&p->rec) != p->rec.crc32)
        return 0;
    if (p->ext.ext_magic != H7_PKT_EXT_MAGIC || p->ext.ext_version != H7_PKT_EXT_VERSION || p->ext.ext_size != H7_PKT_EXT_SIZE)
        return 0;
    for (i = 0; i < 16u; i++) {
        if (p->ext.build_tag[i] != p->rec.build_tag[i])
            return 0;
    }
    if (h7_crash_ext_crc32(&p->ext) != p->ext.ext_crc32)
        return 0;
    if (p->ext.report_id != h7_crash_report_id(p))
        return 0;
    return 1;
}

int h7_crash_rb_is_pending(const u32 rb[4])
{
    if (!rb)
        return 0;
    return rb[0] == H7_PKT_RB_MAGIC && (rb[3] & H7_RB_FLAG_PKT_PEND) != 0u;
}

int h7_crash_rb_choose_reboot(u32 magic, u32 fails, int cold_opt_in)
{
    if (cold_opt_in)
        return H7_RECOVER_COLD;
    if (magic == H7_PKT_RB_MAGIC && fails >= H7_PKT_WARM_MAX)
        return H7_RECOVER_NONE;
    return H7_RECOVER_WARM;
}

void h7_crash_rb_set_pending(volatile u32 *rb, u32 fails, u32 cause_stage)
{
    if (!rb)
        return;
    rb[0] = 0u;
    __asm__ volatile("" ::: "memory");
    rb[1] = fails;
    rb[2] = cause_stage;
    rb[3] = H7_RB_FLAG_PKT_PEND;
    __asm__ volatile("" ::: "memory");
    rb[0] = H7_PKT_RB_MAGIC;
}

void h7_crash_rb_clear_pending(volatile u32 *rb)
{
    u32 flags;
    if (!rb || rb[0] != H7_PKT_RB_MAGIC)
        return;
    flags = rb[3] & ~H7_RB_FLAG_PKT_PEND;
    rb[0] = 0u;
    __asm__ volatile("" ::: "memory");
    rb[3] = flags;
    __asm__ volatile("" ::: "memory");
    rb[0] = H7_PKT_RB_MAGIC;
}

void h7_crash_fname83(char out[13], u32 report_id)
{
    static const char fn[] = H7_CRASH_FNAME;
    u32 i;
    (void)report_id;
    if (!out)
        return;
    for (i = 0u; i < sizeof(fn); i++)
        out[i] = fn[i];
}

#ifdef TELEM
static u32 h7_put_hex8(char *buf, u32 n, u32 cap, u32 val)
{
    static const char hx[] = "0123456789ABCDEF";
    int sh;
    for (sh = 28; sh >= 0 && n + 1u < cap; sh -= 4)
        buf[n++] = hx[(val >> sh) & 0xFu];
    return n;
}
#endif

u32 h7_crash_ui_format(char *buf, u32 cap)
{
#ifdef TELEM
    static const char pre[] = "Crash recovered [v=";
    static const char mid[] = " id=";
    static const char suf[] = "]! Upload h720\\crash\\CRASH.BIN before next crash.";
    u32 i, n = 0u;
    if (!buf || cap == 0u)
        return 0u;
    if (!g_h7_crash_ui.pending) {
        buf[0] = '\0';
        return 0u;
    }
    for (i = 0u; i + 1u < sizeof(pre) && n + 1u < cap; i++)
        buf[n++] = pre[i];
    n = h7_put_hex8(buf, n, cap, g_h7_crash_packet.rec.vector);
    for (i = 0u; i + 1u < sizeof(mid) && n + 1u < cap; i++)
        buf[n++] = mid[i];
    n = h7_put_hex8(buf, n, cap, g_h7_crash_ui.report_id);
    for (i = 0u; i + 1u < sizeof(suf) && n + 1u < cap; i++)
        buf[n++] = suf[i];
    buf[n] = '\0';
    return n;
#else
    static const char msg[] = "Crash recovered! Upload h720\\crash\\CRASH.BIN to GitHub before another crash overwrites it.";
    u32 i, n = 0u, mlen = sizeof(msg) - 1u;
    if (!buf || cap == 0u)
        return 0u;
    if (!g_h7_crash_ui.pending) {
        buf[0] = '\0';
        return 0u;
    }
    for (i = 0u; i < mlen && n + 1u < cap; i++)
        buf[n++] = msg[i];
    buf[n] = '\0';
    return n;
#endif
}

int h7_crash_boot_flush(volatile u32 *rb, struct h7_crash_packet *p,
                        const struct h7_crash_fs_ops *fs,
                        struct h7_crash_ui_state *ui)
{
    u32 snap[4], i;
    char fname[13];
    if (!rb || !p || !fs || !ui)
        return 0;
    for (i = 0; i < 4u; i++)
        snap[i] = rb[i];
    if (!h7_crash_rb_is_pending(snap))
        return 0;
    if (!h7_crash_packet_valid(p)) {
        h7_crash_rb_clear_pending(rb);
        return 0;
    }
    h7_crash_fname83(fname, p->ext.report_id);
    if (fs->mkdir_crash && fs->mkdir_crash() != 0)
        return 0;
    if (!fs->write_atomic || fs->write_atomic(fname, p, H7_PKT_SIZE) != 0)
        return 0;
    /* Single fixed CRASH.BIN is overwritten atomically via CRASH.BI~ -> CRASH.BIN; no rotation prune needed. */
    h7_crash_rb_clear_pending(rb);
    ui->pending = 1u;
    ui->report_id = p->ext.report_id;
    ui->flushed = 1u;
    for (i = 0; i < 13u; i++)
        ui->fname[i] = fname[i];
    return 1;
}
int h7_crash_synthesize_from_rb(const wd_rb_t *rb, struct h7_crash_packet *out,
                                volatile u32 *pend_rb)
{
    u8 *b;
    u32 i;
    if (!rb || !out || !wd_rb_valid(rb))
        return 0;
    if ((rb->flags & WD_FLAG_HEALTHY) != 0u || rb->cause == WD_CAUSE_NONE)
        return 0;
    b = (u8 *)out;
    for (i = 0u; i < H7_PKT_SIZE; i++)
        b[i] = 0u;
    out->rec.flags = rb->flags;
    out->rec.trigger = (u32)rb->cause;
    out->rec.vector = rb->code;
    out->rec.err_code = rb->fault_extra;
    out->rec.boot_id = rb->boot_id;
    out->rec.eip = rb->eip;
    out->rec.esp = rb->esp;
    out->rec.cr2 = rb->cr2;
    out->rec.telem[H7_TELEM_FRAME] = rb->frame;
    out->rec.telem[H7_TELEM_WHERE] = (u32)rb->stage;
    out->rec.telem[H7_TELEM_SEQ] = (u32)rb->fails;
    /* Keep nv2a[] strictly for caller-read MMIO register values (zeroed here).
     * Preserve harvested EP fault words (eip_ring[0..3]) in stack[0..3] with
     * stack_valid_mask = 0xFu so nothing is lost across warm reboot. */
    h7_crash_set_stack(&out->rec, rb->eip_ring, 4u);
    {
        static const char syn_tag[] = "H7RB-SYN";
        for (i = 0u; i < sizeof(syn_tag) - 1u; i++)
            out->rec.build_tag[i] = syn_tag[i];
    }
    out->ext.bsp_idx = (u32)rb->stage;
    out->ext.scene_flags = rb->flags;
    h7_crash_packet_seal(out);
    if (pend_rb)
        h7_crash_rb_set_pending(pend_rb, (u32)rb->fails,
                                (u32)rb->cause | ((u32)rb->stage << 16));
    return 1;
}

void h7_crash_fill_live_telem(struct h7_crash_record *r, u32 uptime_ms,
                              const char *build_tag, u32 dv_mem_bytes,
                              u32 gpu_wait_cyc, u32 dv_refused_cnt)
{
    u32 i;
    if (!r)
        return;
    r->uptime_ms = uptime_ms;
    r->telem[H7_TELEM_DV_MEM] = dv_mem_bytes;
    r->telem[H7_TELEM_GPU_WAIT] = gpu_wait_cyc;
    r->telem[H7_TELEM_REFUSED] = dv_refused_cnt;
    if (build_tag) {
        for (i = 0u; i < 16u; i++)
            r->build_tag[i] = 0;
        for (i = 0u; i < 15u && build_tag[i]; i++)
            r->build_tag[i] = build_tag[i];
    }
}

void h7_crash_fill_ext_repro(struct h7_crash_ext *e, const char *map_name,
                             u32 bsp_idx, u32 scene_flags,
                             const u32 gov_lv[6], u32 gov_allow,
                             u32 gov_res_steps)
{
    u32 i;
    if (!e)
        return;
    if (map_name) {
        for (i = 0u; i < 32u; i++)
            e->map_name[i] = 0;
        for (i = 0u; i < 31u && map_name[i]; i++)
            e->map_name[i] = map_name[i];
    }
    e->bsp_idx = bsp_idx;
    e->scene_flags = scene_flags;
    if (gov_lv) {
        for (i = 0u; i < 6u; i++)
            e->gov_lv[i] = gov_lv[i];
    }
    e->gov_allow = gov_allow;
    e->gov_res_steps = gov_res_steps;
}

void h7_crash_pkt_persist_init(void *page)
{
    u8 *b = (u8 *)page;
    u32 i;
    if (!b)
        return;
    for (i = 0u; i < H7_PKT_PERSIST_SIZE; i++)
        b[i] = 0u;
}

int h7_crash_pkt_handoff_write(void *page, const struct h7_crash_packet *p)
{
    struct h7_pkt_persist_page *pg = (struct h7_pkt_persist_page *)page;
    const u8 *src = (const u8 *)p;
    u8 *dst;
    u32 i;
    if (!pg || !p || !h7_crash_packet_valid(p))
        return 0;
    pg->magic = 0u;
    __asm__ volatile("" ::: "memory");
    pg->version = H7_PKT_PERSIST_VERSION;
    pg->payload_size = H7_PKT_SIZE;
    pg->reserved = 0u;
    dst = (u8 *)&pg->pkt;
    for (i = 0u; i < H7_PKT_SIZE; i++)
        dst[i] = src[i];
    __asm__ volatile("" ::: "memory");
    pg->magic = H7_PKT_PERSIST_MAGIC;
    return 1;
}

int h7_crash_pkt_handoff_take(void *page, struct h7_crash_packet *out)
{
    struct h7_pkt_persist_page *pg = (struct h7_pkt_persist_page *)page;
    const u8 *src;
    u8 *dst = (u8 *)out;
    u32 i;
    if (!pg || !out)
        return 0;
    if (pg->magic != H7_PKT_PERSIST_MAGIC ||
        pg->version != H7_PKT_PERSIST_VERSION ||
        pg->payload_size != H7_PKT_SIZE)
        return 0;
    src = (const u8 *)&pg->pkt;
    for (i = 0u; i < H7_PKT_SIZE; i++)
        dst[i] = src[i];
    pg->magic = 0u; /* consume once */
    __asm__ volatile("" ::: "memory");
    return h7_crash_packet_valid(out);
}

#ifndef H7_CRUMB_HOSTTEST
#ifndef WD_RB_ORDINAL
#define WD_RB_ORDINAL 448u
#endif
/* #1367: stamp OOM stage/client/req/free into H7CR crumb ring + H7RB and trap into OXOS WdHandoff()
 * so OXOS builds the full 1536-byte CRC-verified H7PK CRASH.BIN and warm-recovers cleanly to game init. */
void h7_wd_oom_recover(u16 stage, u16 client_id, u32 req_bytes, u32 free_kb)
{
    u32 tag_id = ((u32)stage << 16) | (u32)client_id;
    h7_crumb_push(0u, stage, (u16)WD_CRUMB_OOM, ((u32)client_id << 16) | (free_kb & 0xFFFFu), req_bytes);
    if (g_oxos && kx_has(WD_RB_ORDINAL)) {
        wd_rb_t *rb = (wd_rb_t *)kx_export(WD_RB_ORDINAL);
        if (rb) wd_rb_record_fault(rb, (wd_u8)WD_CAUSE_OOM, tag_id, 0u, 0u, req_bytes, free_kb);
    }
    __builtin_trap();
}

void h7_wd_oom_recover_gated(u32 in_drill, u16 stage, u16 client_id, u32 req_bytes, u32 free_kb)
{
    if (!in_drill) h7_wd_oom_recover(stage, client_id, req_bytes, free_kb);
}

void h7_wd_oom_check_ptr(u32 ptr, u16 client_id, u32 req_bytes)
{
    if (!ptr) h7_wd_oom_recover(4u, client_id, req_bytes, mem_arena_free_bytes() >> 10);
}
#endif /* !H7_CRUMB_HOSTTEST */
#endif /* TELEM || PLAYTEST */
