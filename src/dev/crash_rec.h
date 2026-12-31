/* crash_rec.h - crash record, breadcrumb ring, and H7PK playtest packet
 * (#987 S2/S3/PR1/PR2, TELEM || PLAYTEST only: release compiles this to
 * nothing, 0 bytes).
 *
 * The includer provides u8/u16/u32/u64 first (occ.c typedefs in the dev TU;
 * stdint typedefs in tools/hosttest). Definitions are in crumb.c, included
 * by occ.c under TELEM || PLAYTEST (#987 PR 2); the fault caller (rl.c or
 * playtest recovery hook) fills the record/trailer fields and calls
 * h7_crash_seal / h7_crash_packet_seal last.
 *
 * Caller zero/fill contract:
 *   - For H7CR (h7_crash_record): caller fills trigger/vector/err_code/
 *     boot_id/uptime_ms/build_tag/regs/telem/nv2a/watchdog (and calls
 *     h7_crash_set_stack if readable). seal zeroes pad0/reserved and writes
 *     crumbs, telem[CRUMB_HEAD], version, size, crc32, and magic last.
 *   - For H7PK (h7_crash_packet): caller zeroes or fills all caller-owned
 *     ext fields (map_name, cam_*, player_*, bsp_idx, scene_flags,
 *     ft_last) before calling h7_crash_packet_seal(). seal mirrors
 *     rec.build_tag -> ext.build_tag, zeroes ext_reserved, computes
 *     ext_crc32 and report_id, and publishes ext_magic last.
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
#if defined(TELEM) || defined(PLAYTEST)
#ifndef H7_CRASH_REC_H
#define H7_CRASH_REC_H
#include <stddef.h>
#include "../../oxos/kernel/src/diagnostics/wd_rb.h"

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
    u8  eip_bytes[16];                   /* 0x2DC faulting EIP opcodes (#1473/#1476) */
    u8  eip_bytes_len;                   /* 0x2EC 0..16 valid bytes */
    u8  eip_pad[3];                      /* 0x2ED zero */
    u32 reserved[68];                    /* 0x2F0 zero */
};

_Static_assert(sizeof(struct h7_crumb) == 16, "h7_crumb must be 16 B");
_Static_assert(sizeof(struct h7_crash_record) == 1024, "h7_crash_record must be 1024 B");
_Static_assert(offsetof(struct h7_crash_record, crc32) == 0x008, "crc32 offset");
_Static_assert(offsetof(struct h7_crash_record, trigger) == 0x010, "crc range start");
_Static_assert(offsetof(struct h7_crash_record, stack_valid_mask) == 0x0C8, "mask offset");
_Static_assert(offsetof(struct h7_crash_record, crumbs) == 0x0D0, "crumbs offset");
_Static_assert(offsetof(struct h7_crash_record, stack) == 0x1D0, "stack offset");
_Static_assert(offsetof(struct h7_crash_record, eip_bytes) == 0x2DC, "eip_bytes offset");
_Static_assert(offsetof(struct h7_crash_record, eip_bytes_len) == 0x2EC, "eip_bytes_len offset");
_Static_assert(offsetof(struct h7_crash_record, reserved) == 0x2F0, "reserved offset");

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


/* Playtest self-contained crash packet (#987 PR 1, TELEM || PLAYTEST -> 0 B release):
 * 1,536 B H7PK = verbatim 1,024 B H7CR v1 + 512 B H7CP repro trailer. */
#define H7_PKT_EXT_MAGIC   0x50433748u   /* 'H7CP' little-endian */
#define H7_PKT_EXT_VERSION 1u
#define H7_PKT_EXT_SIZE    512u
#define H7_PKT_SIZE        (H7_CRASH_SIZE + H7_PKT_EXT_SIZE)

struct h7_crash_ext {
    u32 ext_magic;                       /* 0x000 H7_PKT_EXT_MAGIC */
    u16 ext_version, ext_size;           /* 0x004 1, 512 */
    u32 ext_crc32;                       /* 0x008 over 0x010..0x1FF */
    u32 report_id;                       /* 0x00C 32-bit GitHub issue report ID */
    char map_name[32];                   /* 0x010 NUL-padded active map */
    char build_tag[16];                  /* 0x030 mirrors rec.build_tag */
    float cam_pos[3], cam_fwd[3];        /* 0x040 camera0 pos + forward */
    float player_pos[3], player_vel[3];  /* 0x058 player origin + velocity */
    float player_yaw_pitch[2];           /* 0x070 yaw, pitch */
    u32 bsp_idx, scene_flags;            /* 0x078 BSP/cluster, scene flags */
    u32 rsv_080[8];                      /* 0x080 reserved (zeroed; binary layout preserved) */
    u32 ft_last[16];                     /* 0x0A0 last 16 frame times */
    u32 ext_reserved[72];                /* 0x0E0 zeroed */
};

struct h7_crash_packet {
    struct h7_crash_record rec;          /* 0x000..0x3FF (1,024 B) */
    struct h7_crash_ext ext;             /* 0x400..0x5FF (512 B) */
};

_Static_assert(sizeof(struct h7_crash_ext) == 512, "h7_crash_ext must be 512 B");
_Static_assert(sizeof(struct h7_crash_packet) == 1536, "h7_crash_packet must be 1536 B");
_Static_assert(offsetof(struct h7_crash_ext, map_name) == 0x010, "ext crc range start");
_Static_assert(offsetof(struct h7_crash_ext, cam_pos) == 0x040, "ext cam_pos offset");
_Static_assert(offsetof(struct h7_crash_ext, player_pos) == 0x058, "ext player_pos offset");
_Static_assert(offsetof(struct h7_crash_ext, rsv_080) == 0x080, "ext rsv_080 offset");
_Static_assert(offsetof(struct h7_crash_ext, ft_last) == 0x0A0, "ext ft_last offset");
_Static_assert(offsetof(struct h7_crash_ext, ext_reserved) == 0x0E0, "ext reserved offset");
_Static_assert(offsetof(struct h7_crash_packet, ext) == 0x400, "packet ext offset");

u32 h7_crash_ext_crc32(const struct h7_crash_ext *e);
u32 h7_crash_report_id(const struct h7_crash_packet *p);
void h7_crash_packet_seal(struct h7_crash_packet *p);
int h7_crash_packet_valid(const struct h7_crash_packet *p);

/* PR 2 (#987): STICKY-slack H7RB pending flag, warm-relaunch guard, FATX 8.3
 * atomic next-boot flush (keep last 8), and minimal PR 3 TV-prompt state.
 *
 * H7RB (16 B in STICKY slack via kern_rb_find/kern_rb_write):
 *   rb[0] = RL_RBMAGIC (0x42523748u)
 *   rb[1] = consecutive crash/fail count (warm relaunch allowed while < 2)
 *   rb[2] = cause | (stage << 16)
 *   rb[3] = flags: bit 0 = healthy, bit 1 = H7_RB_FLAG_PKT_PEND */
#define H7_PKT_RB_MAGIC      0x42523748u /* 'H7RB' little-endian */
#define H7_RB_FLAG_HEALTHY   1u
#define H7_RB_FLAG_PKT_PEND  2u
#define H7_PKT_WARM_MAX      3u          /* unified L5 threshold: matches RL_L5_MAX_FAILS (3u) */
#define H7_PKT_KEEP_MAX      5u          /* retain last 5 crash packets on FATX */
#define H7_PKT_DIR_REL       "h720\\crash"
#define H7_CRASH_FNAME       "CRASH.BIN"

enum {
    H7_RECOVER_NONE = 0,
    H7_RECOVER_WARM = 1,     /* proven sv_relaunch_self() warm reboot */
    H7_RECOVER_COLD = 2      /* opt-in cold reboot path (never forced) */
};

struct h7_crash_ui_state {
    u32 pending;             /* 1 while awaiting PR 3 TV prompt acknowledgement */
    u32 report_id;           /* 32-bit report ID for "open GitHub issue with ID: XXXX" */
    u32 flushed;             /* 1 if packet flushed atomically to h720\crash\<ID>.bin */
    char fname[13];          /* FATX 8.3-safe "<8hex>.bin\0" */
};

/* Callback table for atomic next-boot flush (real FATX fsx.c in console build,
 * fake/mock disk in host tests). All callbacks return 0 on success. */
struct h7_crash_fs_ops {
    int (*mkdir_crash)(void);
    int (*write_atomic)(const char *fname83, const void *buf, u32 len);
    int (*prune_keep8)(u32 keep_max);
};

extern struct h7_crash_packet g_h7_crash_packet;
extern struct h7_crash_ui_state g_h7_crash_ui;

int h7_crash_rb_is_pending(const u32 rb[4]);
int h7_crash_rb_choose_reboot(u32 magic, u32 fails, int cold_opt_in);
void h7_crash_rb_set_pending(volatile u32 *rb, u32 fails, u32 cause_stage);
void h7_crash_rb_clear_pending(volatile u32 *rb);
/* Formats FATX 8.3-safe uppercase hex name "<8hex>.bin\0" into out[13]. */
void h7_crash_fname83(char out[13], u32 report_id);
/* Format ASCII-safe TV recovery prompt from g_h7_crash_ui into buf[cap].
 * Returns chars written (excluding NUL), or 0 when inactive/invalid. */
u32 h7_crash_ui_format(char *buf, u32 cap);
/* Boot-time flush: if H7RB pending and packet valid, writes h720\crash\<ID>.bin
 * atomically via fs, prunes to keep last 8, clears pending flag, and fills
 * g_h7_crash_ui ready for PR 3 TV prompt. Returns 1 if flushed, 0 otherwise. */
int h7_crash_boot_flush(volatile u32 *rb, struct h7_crash_packet *p,
                        const struct h7_crash_fs_ops *fs,
                        struct h7_crash_ui_state *ui);
/* #763 / #987 bridge: synthesize a sealed 1,536 B H7PK packet from a valid,
 * faulted 64 B OXOS H7RB (including harvested EP fault words in eip_ring[1..3]
 * when WD_FLAG_EP_FAULT is set), optionally arming H7_RB_FLAG_PKT_PEND in
 * pend_rb for immediate h7_crash_boot_flush(). Returns 1 if synthesized,
 * 0 if rb is null, invalid, healthy, or has WD_CAUSE_NONE. */
int h7_crash_synthesize_from_rb(const wd_rb_t *rb, struct h7_crash_packet *out,
                                volatile u32 *pend_rb);

/* #987 PR 3: Real H7CR/H7CP filler helpers and 0x1000 B MmPersistContiguousMemory
 * (export 178, PAGE_READWRITE) handoff page so a sealed 1,536 B H7PK survives
 * warm reboot. Layout:
 *   0x000 handoff magic ('H7PK' = 0x4B503748u, written last / cleared on take)
 *   0x004 version (1u)
 *   0x008 payload size (H7_PKT_SIZE = 1536u)
 *   0x00C reserved (0u)
 *   0x010..0x60F sealed struct h7_crash_packet (1,536 B)
 *   0x610..0xFFF zeroed */
#define H7_PKT_PERSIST_MAGIC   0x4B503748u /* 'H7PK' little-endian */
#define H7_PKT_PERSIST_VERSION 1u
#define H7_PKT_PERSIST_SIZE    0x0800u /* 2048 B: fits OXOS export 451 oxos_h7pk[2048] and LDP +0x500..+0xCFF */
#define H7_PKT_PERSIST_OFF     0x0010u

struct h7_pkt_persist_page {
    u32 magic;
    u32 version;
    u32 payload_size;
    u32 reserved;
    struct h7_crash_packet pkt;
    u8  pad[H7_PKT_PERSIST_SIZE - H7_PKT_PERSIST_OFF - H7_PKT_SIZE];
};
_Static_assert(sizeof(struct h7_pkt_persist_page) == H7_PKT_PERSIST_SIZE,
               "h7_pkt_persist_page must be 2048 B");
_Static_assert(sizeof(struct h7_pkt_persist_page) <= 2048u,
               "h7_pkt_persist_page must fit oxos_h7pk[2048]");

void h7_crash_fill_live_telem(struct h7_crash_record *r, u32 uptime_ms,
                              const char *build_tag, u32 dv_mem_bytes,
                              u32 gpu_wait_cyc, u32 dv_refused_cnt);
void h7_crash_fill_ext_repro(struct h7_crash_ext *e, const char *map_name,
                             u32 bsp_idx, u32 scene_flags);
void h7_crash_pkt_persist_init(void *page);
int  h7_crash_pkt_handoff_write(void *page, const struct h7_crash_packet *p);
int  h7_crash_pkt_handoff_take(void *page, struct h7_crash_packet *out);

#endif /* H7_CRASH_REC_H */
#endif /* TELEM || PLAYTEST */
