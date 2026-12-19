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
    static const char hex[] = "0123456789ABCDEF";
    u32 i;
    if (!out)
        return;
    for (i = 0; i < 8u; i++)
        out[i] = hex[(report_id >> (28u - i * 4u)) & 0xFu];
    out[8]  = '.';
    out[9]  = 'b';
    out[10] = 'i';
    out[11] = 'n';
    out[12] = '\0';
}

u32 h7_crash_ui_format(char *buf, u32 cap)
{
    static const char prefix[] = "Crash recovered - open GitHub issue with crash report ID: ";
    static const char hex[] = "0123456789ABCDEF";
    char id_buf[8];
    u32 i, n = 0u, plen = sizeof(prefix) - 1u;
    if (!buf || cap == 0u)
        return 0u;
    if (!g_h7_crash_ui.pending) {
        buf[0] = '\0';
        return 0u;
    }
    for (i = 0u; i < 8u; i++)
        id_buf[i] = hex[(g_h7_crash_ui.report_id >> (28u - i * 4u)) & 0xFu];
    for (i = 0u; i < plen && n + 1u < cap; i++)
        buf[n++] = prefix[i];
    for (i = 0u; i < 8u && n + 1u < cap; i++)
        buf[n++] = id_buf[i];
    buf[n] = '\0';
    return n;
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
    if (fs->prune_keep8)
        (void)fs->prune_keep8(H7_PKT_KEEP_MAX);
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
    for (i = 0u; i < 4u; i++)
        out->rec.nv2a[i] = rb->eip_ring[i];
    out->ext.bsp_idx = (u32)rb->stage;
    out->ext.scene_flags = rb->flags;
    h7_crash_packet_seal(out);
    if (pend_rb)
        h7_crash_rb_set_pending(pend_rb, (u32)rb->fails,
                                (u32)rb->cause | ((u32)rb->stage << 16));
    return 1;
}
#endif /* TELEM || PLAYTEST */
