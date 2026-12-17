/* crash_rec.h - dev crash record + breadcrumb ring (#987 S2, TELEM only:
 * release and playtest compile this to nothing, 0 bytes).
 *
 * The includer provides u8/u16/u32/u64 first (helpers.h in the dev TU, as
 * rl.c assumes; stdint typedefs in tools/hosttest). Definitions are in
 * crumb.c; nothing here is wired into a build yet - the slice that fills a
 * record includes crumb.c and writes magic/crc last.
 *
 * Layout is exact, little-endian, no implicit padding (explicit pad0):
 *   0x000 magic/version/size/crc32/flags   0x074 telem[8]
 *   0x010 trigger/vector/err_code/boot_id  0x094 nv2a[12] (values only;
 *   0x020 uptime_ms, build_tag[16]               register order is the
 *   0x034 x86 regs                               writer's to pin, S3)
 *   0x0C8 stack_valid_mask (bit i: stack[i] valid)
 *   0x0D0 crumbs[16]  0x1D0 stack[64]  0x2D0 watchdog  0x2DC reserved[73]
 * crc32 covers bytes 0x010..0x3FF, so header fields may be sealed after it
 * is computed. telem[] slots are the writer's (seq/presents/where/...);
 * telem[6] is reserved for g_h7_crumb_head so a reader knows how many
 * crumbs are valid. Reserved words must be written zero. */
#ifdef TELEM
#ifndef H7_CRASH_REC_H
#define H7_CRASH_REC_H
#include <stddef.h>

#define H7_CRASH_MAGIC   0x52433748u     /* 'H7CR' little-endian */
#define H7_CRASH_VERSION 1u
#define H7_CRASH_SIZE    1024u
#define H7_CRUMB_N       16u

struct h7_crumb {
    u32 ms;
    u16 stage, flags;
    u32 arg0, arg1;
};

struct h7_crash_record {
    u32 magic;                           /* 0x000 H7_CRASH_MAGIC */
    u16 version, size;                   /* 0x004 1, 1024 */
    u32 crc32;                           /* 0x008 over 0x010..0x3FF */
    u32 flags;                           /* 0x00C writer-defined */
    u32 trigger, vector, err_code, boot_id; /* 0x010 */
    u32 uptime_ms;                       /* 0x020 */
    char build_tag[16];                  /* 0x024 NUL-padded */
    u32 eax, ebx, ecx, edx, esi, edi, ebp, esp, eip, eflags; /* 0x034 */
    u32 cr0, cr2, cr3;                   /* 0x05C */
    u16 cs, ss, ds, es, fs, gs;          /* 0x068 */
    u32 telem[8];                        /* 0x074 */
    u32 nv2a[12];                        /* 0x094 */
    u32 pad0;                            /* 0x0C4 zero */
    u64 stack_valid_mask;                /* 0x0C8 */
    struct h7_crumb crumbs[H7_CRUMB_N];  /* 0x0D0 oldest first */
    u32 stack[64];                       /* 0x1D0 */
    u32 wd_last_kick_ms, wd_deadline_ms, wd_period_ms; /* 0x2D0 */
    u32 reserved[73];                    /* 0x2DC zero */
};

_Static_assert(sizeof(struct h7_crumb) == 16, "h7_crumb must be 16 B");
_Static_assert(sizeof(struct h7_crash_record) == 1024, "h7_crash_record must be 1024 B");
_Static_assert(offsetof(struct h7_crash_record, crc32) == 0x008, "crc32 offset");
_Static_assert(offsetof(struct h7_crash_record, trigger) == 0x010, "crc range start");
_Static_assert(offsetof(struct h7_crash_record, stack_valid_mask) == 0x0C8, "mask offset");
_Static_assert(offsetof(struct h7_crash_record, crumbs) == 0x0D0, "crumbs offset");
_Static_assert(offsetof(struct h7_crash_record, stack) == 0x1D0, "stack offset");
_Static_assert(offsetof(struct h7_crash_record, reserved) == 0x2DC, "reserved offset");

extern struct h7_crumb g_h7_crumbs[H7_CRUMB_N];
extern volatile u32 g_h7_crumb_head;     /* total pushes, monotonic */

/* Single producer (ISR-safe: no locks, calls or allocation, O(1)); the slot
 * is written first and g_h7_crumb_head published last. */
void h7_crumb_push(u32 ms, u16 stage, u16 flags, u32 arg0, u32 arg1);
/* Oldest-to-newest into out[16]; unused tail entries are zeroed. Exact when
 * the producer is quiesced (the crash case); best-effort while it runs. */
void h7_crumb_snapshot(struct h7_crumb out[H7_CRUMB_N]);
/* IEEE 802.3 CRC-32 over record bytes 0x010..0x3FF; 0 if r is null. */
u32 h7_crash_crc32(const struct h7_crash_record *r);

#endif /* H7_CRASH_REC_H */
#endif /* TELEM */
