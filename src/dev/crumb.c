/* crumb.c - breadcrumb ring + crash-record CRC (#987 S2, TELEM only, so
 * release and playtest get 0 bytes). Not wired into a build yet: the slice
 * that fills a crash record includes this file in the dev TU (u8/u16/u32/u64
 * already provided, as rl.c assumes) or compiles it with those typedefs. */
#ifdef TELEM
#include "crash_rec.h"

struct h7_crumb g_h7_crumbs[H7_CRUMB_N];
volatile u32 g_h7_crumb_head;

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
#endif /* TELEM */
