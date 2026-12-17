/* SPDX-License-Identifier: MIT
 * wd_rb.h - Watchdog #763 Slice 1: L0 Recovery Block (64 bytes, versioned & expandable for #987).
 *
 * Pure freestanding C99 / C++17 header shared between HaloCeHD (dev/playtest only, 0 release bytes)
 * and OXOS (XK_PERSIST section, exported as ordinal 448 oxos_wd_rb).
 *
 * Persistence:
 *   - Lives in OXOS .persist (XK_PERSIST): survives HalReturnToFirmware(2) / KiQuickReboot intact.
 *   - Zeroed on cold boot (fresh kernel image load): magic absent -> fresh init on next boot.
 *
 * Tear-safety rule:
 *   - wd_rb_seal() clears magic to 0, writes version/size/crc32, and writes magic ('H7RB') LAST.
 *   - Any interrupted write or uninitialized RAM fails wd_rb_valid().
 */
#ifndef H7_WD_RB_H
#define H7_WD_RB_H

typedef unsigned char  wd_u8;
typedef unsigned short wd_u16;
typedef unsigned int   wd_u32;

#define WD_RB_MAGIC      0x42523748u  /* "H7RB" little-endian */
#define WD_RB_VERSION    1u
#define WD_RB_SIZE       64u
#define WD_RB_MAX_FAILS  3u

/* Fault cause codes */
#define WD_CAUSE_NONE     0u
#define WD_CAUSE_EXC      1u          /* unhandled CPU exception (bugcheck 0x1E) */
#define WD_CAUSE_BUGCHECK 2u          /* KeBugCheck / KeBugCheckEx */
#define WD_CAUSE_HANG     3u          /* watchdog hang / timeout (Slice 2) */
#define WD_CAUSE_DF       4u          /* double fault (#DF) / unexpected exception */

/* Boot stage breadcrumbs */
#define WD_STAGE_EARLY     0u
#define WD_STAGE_OXOS_INIT 1u
#define WD_STAGE_GAME_INIT 2u
#define WD_STAGE_MENU      3u
#define WD_STAGE_IN_GAME   4u

/* Recovery modes */
#define WD_MODE_NORMAL         0u
#define WD_MODE_RECOVERY_SHELL 1u

/* Runtime arming & flavour flags (release never arms RB -> 0 release impact) */
#define WD_FLAG_ARMED     (1u << 0)   /* dev/playtest armed L1 OXOS handoff */
#define WD_FLAG_PLAYTEST  (1u << 1)   /* playtest flavour: cold reboot on fails >= 3 */
#define WD_FLAG_HEALTHY   (1u << 2)   /* current boot reached healthy steady state */

typedef struct wd_rb {
    /* Header: 16 bytes (0x00..0x0F) */
    wd_u32 magic;       /* 0x00: WD_RB_MAGIC ('H7RB') */
    wd_u16 version;     /* 0x04: WD_RB_VERSION (1) */
    wd_u16 size;        /* 0x06: WD_RB_SIZE (64) */
    wd_u32 crc32;       /* 0x08: IEEE 802.3 CRC-32 over 64 B with crc32 field = 0 */
    wd_u8  fails;       /* 0x0C: consecutive unhealthy boot counter (0..255) */
    wd_u8  cause;       /* 0x0D: WD_CAUSE_* */
    wd_u8  stage;       /* 0x0E: WD_STAGE_* */
    wd_u8  mode;        /* 0x0F: WD_MODE_* (0=normal, 1=recovery_shell) */

    /* Crash / state payload: 32 bytes (0x10..0x2F) */
    wd_u32 flags;       /* 0x10: WD_FLAG_* */
    wd_u32 code;        /* 0x14: exception code, bugcheck code, or vector */
    wd_u32 eip;         /* 0x18: faulting EIP (or bugcheck caller) */
    wd_u32 esp;         /* 0x1C: faulting ESP */
    wd_u32 cr2;         /* 0x20: CR2 / faulting address / bugcheck P1 */
    wd_u32 frame;       /* 0x24: game frame counter */
    wd_u32 boot_id;     /* 0x28: monotonic boot counter across quick reboots */
    wd_u32 fault_extra; /* 0x2C: extra fault info (error code / vector / P3) */

    /* Expansion / #987 crash suite ring: 16 bytes (0x30..0x3F) */
    wd_u32 eip_ring[4]; /* 0x30..0x3F: recent faulting EIPs ([0] = newest) */
} wd_rb_t;

typedef char wd_rb_size_check_[(sizeof(wd_rb_t) == WD_RB_SIZE) ? 1 : -1];
typedef char wd_rb_u32_check_[(sizeof(wd_u32) == 4u) ? 1 : -1];

/* Compact bitwise IEEE 802.3 CRC-32 over 64-byte RB (magic bytes read as WD_RB_MAGIC, crc32 field as 0). */
static inline wd_u32 wd_rb_crc32(const wd_rb_t *rb)
{
    const wd_u8 *p = (const wd_u8 *)rb;
    wd_u32 crc = 0xFFFFFFFFu;
    wd_u32 i, b;
    for (i = 0; i < WD_RB_SIZE; i++) {
        wd_u8 v;
        if (i < 4u)
            v = (wd_u8)((WD_RB_MAGIC >> (8u * i)) & 0xFFu);
        else if (i >= 8u && i < 12u)
            v = 0u;
        else
            v = p[i];
        crc ^= (wd_u32)v;
        for (b = 0; b < 8u; b++)
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

static inline void wd_rb_seal(wd_rb_t *rb)
{
    volatile wd_u32 *vmagic = &rb->magic;
    volatile wd_u32 *vcrc = &rb->crc32;
    wd_u32 crc;
    *vmagic = 0u;
    rb->version = (wd_u16)WD_RB_VERSION;
    rb->size = (wd_u16)WD_RB_SIZE;
    *vcrc = 0u;
    crc = wd_rb_crc32(rb);
    *vcrc = crc;
    *vmagic = WD_RB_MAGIC;
}

static inline int wd_rb_valid(const wd_rb_t *rb)
{
    if (!rb) return 0;
    if (rb->magic != WD_RB_MAGIC) return 0;
    if (rb->version != (wd_u16)WD_RB_VERSION) return 0;
    if (rb->size != (wd_u16)WD_RB_SIZE) return 0;
    return rb->crc32 == wd_rb_crc32(rb);
}

static inline void wd_rb_init(wd_rb_t *rb)
{
    wd_u8 *p = (wd_u8 *)rb;
    wd_u32 i;
    if (!rb) return;
    for (i = 0; i < WD_RB_SIZE; i++) p[i] = 0u;
    rb->boot_id = 1u;
    wd_rb_seal(rb);
}

/* Called at boot (game_init): preserves prior crash history if valid, else initializes fresh. */
static inline void wd_rb_boot_enter(wd_rb_t *rb, wd_u32 flags)
{
    if (!rb) return;
    if (!wd_rb_valid(rb)) {
        wd_rb_init(rb);
    } else {
        rb->boot_id++;
    }
    rb->flags = flags & ~WD_FLAG_HEALTHY;
    rb->stage = (wd_u8)WD_STAGE_GAME_INIT;
    wd_rb_seal(rb);
}

static inline void wd_rb_set_stage(wd_rb_t *rb, wd_u8 stage)
{
    if (!wd_rb_valid(rb)) return;
    rb->stage = stage;
    wd_rb_seal(rb);
}

/* Reset consecutive fail counter and recovery mode once the boot is confirmed healthy. */
static inline void wd_rb_mark_healthy(wd_rb_t *rb)
{
    if (!wd_rb_valid(rb)) return;
    rb->fails = 0u;
    rb->mode = (wd_u8)WD_MODE_NORMAL;
    rb->flags |= WD_FLAG_HEALTHY;
    wd_rb_seal(rb);
}

/* Record a fatal exception / bugcheck / hang / #DF and escalate fails (3+ -> recovery_shell). */
static inline void wd_rb_record_fault(wd_rb_t *rb, wd_u8 cause, wd_u32 code,
                                      wd_u32 eip, wd_u32 esp, wd_u32 cr2, wd_u32 extra)
{
    if (!rb) return;
    if (!wd_rb_valid(rb)) wd_rb_init(rb);
    rb->eip_ring[3] = rb->eip_ring[2];
    rb->eip_ring[2] = rb->eip_ring[1];
    rb->eip_ring[1] = rb->eip_ring[0];
    rb->eip_ring[0] = eip;
    rb->cause = cause;
    rb->code = code;
    rb->eip = eip;
    rb->esp = esp;
    rb->cr2 = cr2;
    rb->fault_extra = extra;
    rb->flags &= ~WD_FLAG_HEALTHY;
    if (rb->fails < 255u) rb->fails++;
    if (rb->fails >= WD_RB_MAX_FAILS) rb->mode = (wd_u8)WD_MODE_RECOVERY_SHELL;
    wd_rb_seal(rb);
}

#endif /* H7_WD_RB_H */
