/* crumb.c - breadcrumb ring + crash-record CRC/seal (#987 S2/S3, TELEM
 * only, so release and playtest get 0 bytes). occ.c includes this file in
 * the dev TU (u8/u16/u32/u64 already provided) before dev/rl.c. */
#ifdef TELEM
#include "crash_rec.h"

struct h7_crumb g_h7_crumbs[H7_CRUMB_N];
volatile u32 g_h7_crumb_head;
struct h7_crash_record g_h7_crash_record;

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
    const u8 *p = (const u8 *)r;
    u32 crc = 0xFFFFFFFFu, i;
    int bit;
    if (!r)
        return 0;
    for (i = 0x010u; i < H7_CRASH_SIZE; i++) {
        crc ^= p[i];
        for (bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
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
#endif /* TELEM */
