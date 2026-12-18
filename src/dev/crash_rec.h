/* crash_rec.h - dev crash record + breadcrumb ring (#987 S2, TELEM only:
 * release and playtest compile this to nothing, 0 bytes).
 *
 * The includer provides u8/u16/u32/u64 first (occ.c typedefs in the dev TU;
 * stdint typedefs in tools/hosttest). Definitions are in crumb.c, included
 * by occ.c under TELEM (#987 S3); the fault caller (rl.c) fills the record
 * fields and calls h7_crash_seal last.
 *
 * Layout is exact, little-endian, no implicit padding (explicit pad0):
 *   0x000 magic/version/size/crc32/flags   0x074 telem[8]
 *   0x010 trigger/vector/err_code/boot_id  0x094 nv2a[12] (values only;
 *   0x020 uptime_ms, build_tag[16]               register order is the
 *   0x034 x86 regs                               writer's to pin, S3)
 *   0x0C8 stack_valid_mask (bit i: stack[i] valid)
 *   0x0D0 crumbs[16]  0x1D0 stack[64]  0x2D0 watchdog  0x2DC reserved[73]
 * crc32 covers bytes 0x010..0x3FF, so header fields may be sealed after it
 * is computed. telem[] slots are pinned below (H7_TELEM_*); telem[6] is
 * written by h7_crash_seal from g_h7_crumb_head so a reader knows how many
 * crumbs are valid. nv2a[] holds caller-read register values only: the
 * writer never touches MMIO in fault context, and the register list/order
 * still needs the #987 section 1.1 ratification (indices are stable, the
 * meanings are the caller's until then). Reserved words are zeroed by seal. */
#ifdef TELEM
#ifndef H7_CRASH_REC_H
#define H7_CRASH_REC_H
#include <stddef.h>

#define H7_CRASH_MAGIC   0x52433748u     /* 'H7CR' little-endian */
#define H7_CRASH_VERSION 1u
#define H7_CRASH_SIZE    1024u
#define H7_CRUMB_N       16u

/* telem[] slot meanings (#987 S3 pin; caller fills all but CRUMB_HEAD). */
enum {
    H7_TELEM_FRAME = 0,      /* frame/present count (occ_frame_no) */
    H7_TELEM_WHERE,          /* last stage/where code */
    H7_TELEM_SEQ,            /* telemetry sequence number */
    H7_TELEM_DV_MEM,         /* dev allocator live bytes (dv_mem) */
    H7_TELEM_GPU_WAIT,       /* last GPU wait, cycles */
    H7_TELEM_TSC_LO,         /* rdtsc low word at capture */
    H7_TELEM_CRUMB_HEAD,     /* g_h7_crumb_head, written by seal */
    H7_TELEM_REFUSED         /* refused allocations/drops (dv_refused) */
};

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
extern struct h7_crash_record g_h7_crash_record; /* the one dev record; xbx peeks it by symbol */

/* Single producer (ISR-safe: no locks, calls or allocation, O(1)); the slot
 * is written first and g_h7_crumb_head published last. */
void h7_crumb_push(u32 ms, u16 stage, u16 flags, u32 arg0, u32 arg1);
/* Oldest-to-newest into out[16]; unused tail entries are zeroed. Exact when
 * the producer is quiesced (the crash case); best-effort while it runs. */
void h7_crumb_snapshot(struct h7_crumb out[H7_CRUMB_N]);
/* IEEE 802.3 CRC-32 over record bytes 0x010..0x3FF; 0 if r is null. */
u32 h7_crash_crc32(const struct h7_crash_record *r);
/* Copy up to 64 stack words from sp (caller guarantees n readable words;
 * the writer must not probe a possibly-unmapped fault stack itself) and set
 * stack_valid_mask to exactly the copied words; the rest are zeroed. */
void h7_crash_set_stack(struct h7_crash_record *r, const u32 *sp, u32 n);
/* Seal a caller-filled record: clears magic first (a reused record never
 * reads as valid mid-fill), snapshots the crumbs, pins telem[CRUMB_HEAD],
 * zeroes pad0/reserved, sets version/size, computes crc32, and publishes
 * magic last behind a barrier. No locks, calls or allocation. Null is a
 * no-op. Register/telem/nv2a/watchdog/build_tag fields are the caller's:
 * fault regs come from its trap frame, not from the writer's own context. */
void h7_crash_seal(struct h7_crash_record *r);

#endif /* H7_CRASH_REC_H */
#endif /* TELEM */
