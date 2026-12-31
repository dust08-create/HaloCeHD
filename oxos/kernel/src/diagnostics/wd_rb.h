/* SPDX-License-Identifier: MIT
 * wd_rb.h - Watchdog #763 Slice 1: L0 Recovery Block (64 bytes, versioned & expandable for #987).
 *
 * Pure freestanding C99 / C++17 header shared between HaloCeHD (dev/playtest only, 0 release bytes)
 * and OXOS (XK_PERSIST section, exported as ordinal 448 oxos_wd_rb).
 * Slice 2 (end of file) adds a separate 64-byte heartbeat block, wd_hb_t; the H7RB layout below is unchanged.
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
#define WD_CAUSE_NONE        0u
#define WD_CAUSE_EXC         1u          /* unhandled CPU exception (bugcheck 0x1E) */
#define WD_CAUSE_BUGCHECK    2u          /* KeBugCheck / KeBugCheckEx */
#define WD_CAUSE_HANG        3u          /* watchdog hang / timeout (Slice 2) */
#define WD_CAUSE_DF          4u          /* double fault (#DF) / unexpected exception */
#define WD_CAUSE_FW_RET      5u          /* HalReturnToFirmware(Routine != 2) trapped (#763) */
#define WD_CAUSE_SMC         6u          /* unexpected SMC reset event trapped (#763) */
#define WD_CAUSE_GPU_QUIESCE 7u          /* PGRAPH still wedged in KiQuickRebootQuiesce (#763) */
#define WD_CAUSE_REENTRANT   8u          /* re-entrant fault inside WdHandoff (#763) */
#define WD_CAUSE_OOM         9u          /* fatal 64MB/heap OOM recovery (#1367) */
#define WD_CRUMB_OOM         0x4F4Fu     /* 'OO' crumb flags tag in H7CR ring (#1367) */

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
#define WD_FLAG_HEALTHY     (1u << 2)   /* current boot reached healthy steady state */
#define WD_FLAG_COLD_OPT_IN (1u << 3)   /* explicit opt-in: cold reset on fails >= 3 (warm recovery is default) */
#define WD_FLAG_EP_FAULT    (1u << 4)   /* eip_ring[1..3] hold harvested EP fault words (flag, seq, ticks) */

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

/* #763 full crash-record live game context descriptor, registered at boot by dev/playtest
 * Halo into unused tail H720H7Pk + WD_GAME_CTX_OFF (0x700..0x747 of 2048 B export 451).
 * OXOS WdHandoff reads every address through MmIsAddressValid() at fault time. */
#define WD_GAME_CTX_OFF   0x700u
#define WD_GAME_CTX_MAGIC 0x58473748u /* 'H7GX' little-endian */
#define WD_GAME_CTX_VER   1u
typedef struct wd_game_ctx {
    wd_u32 magic;         /* 0x00 WD_GAME_CTX_MAGIC (written last) */
    wd_u32 version;       /* 0x04 WD_GAME_CTX_VER */
    wd_u32 crumbs_va;     /* 0x08 &g_h7_crumbs[0] (16 * 16 B) */
    wd_u32 crumb_head_va; /* 0x0C &g_h7_crumb_head (u32) */
    wd_u32 dv_mem_va;     /* 0x10 &dv_mem (u32, or 0 in playtest) */
    wd_u32 frame_va;      /* 0x14 &occ_frame_no / &pt_ft_n (u32) */
    wd_u32 gov_lv_va;     /* 0x18 &gov_lv[0] (u8[8]) */
    wd_u32 gov_allow_va;  /* 0x1C &gov_allow (u32) */
    wd_u32 gov_res_va;    /* 0x20 &gov_res_steps (u32) */
    wd_u32 pt_ft_va;      /* 0x24 &pt_ft[0][0] (1024 * 3 * u16, or 0) */
    wd_u32 pt_ft_n_va;    /* 0x28 &pt_ft_n (u32, or 0) */
    wd_u32 map_va;        /* 0x2C 0x2DE9E4 (Halo map name, 32 B) */
    wd_u32 bsp_va;        /* 0x30 0x1F845C (s16 bsp_idx) */
    wd_u32 cam_va;        /* 0x34 0x271550 (float[3] pos, +0x20 float[3] fwd) */
    char   build_tag[16]; /* 0x38 NUL-padded build tag */
} wd_game_ctx_t;
typedef char wd_game_ctx_size_check_[(sizeof(wd_game_ctx_t) == 72u) ? 1 : -1];

/* #763 Recovery PR 2: EP co-host P: RAM MMIO apertures (read-only harvest before APU quiesce). */
#define WD_EP_MMIO_EPRST      0xFE85FFFCu /* NV_PAPU_EPRST (active-low: 3 = EP+DSP running) */
#define WD_EP_EPRST_RUN       3u          /* RST | DSPRST: required before reading EP P: RAM MMIO */
#define WD_EP_MMIO_MAGIC      0xFE85A5C4u /* P_MAGIC (P:$0171) */
#define WD_EP_MMIO_TICKS      0xFE85A5D0u /* P_EP_TICKS (P:$0174) */
#define WD_EP_MMIO_FAULT_FLAG 0xFE85A5DCu /* P_FAULT_FLAG (P:$0177) */
#define WD_EP_MMIO_FAULT_SEQ  0xFE85A5E0u /* P_FAULT_SEQ (P:$0178) */
#define WD_EP_MAGIC_VALUE     0x00483745u /* 'H7E' (24-bit zero-extended) */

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
    rb->cause = (wd_u8)WD_CAUSE_NONE;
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
    rb->flags &= ~(WD_FLAG_HEALTHY | WD_FLAG_EP_FAULT);
    if (rb->fails < 255u) rb->fails++;
    if (rb->fails >= WD_RB_MAX_FAILS) rb->mode = (wd_u8)WD_MODE_RECOVERY_SHELL;
    wd_rb_seal(rb);
}

/* Store harvested EP fault snapshot into H7RB eip_ring[1..3] (preserves 64 B layout and eip_ring[0]) and reseal. */
static inline void wd_rb_store_ep_fault(wd_rb_t *rb, wd_u32 fault_flag, wd_u32 fault_seq, wd_u32 ep_ticks)
{
    if (!rb || !wd_rb_valid(rb)) return;
    rb->eip_ring[1] = fault_flag;
    rb->eip_ring[2] = fault_seq;
    rb->eip_ring[3] = ep_ticks;
    rb->flags |= WD_FLAG_EP_FAULT;
    wd_rb_seal(rb);
}

/* ------------------------------------------------------------------------------------------------------------------------------------------
 * #763 Slice 2: the 1 kHz heartbeat watchdog. Its state is a second 64-byte block, wd_hb_t ('H7HB'), beside the H7RB above, never inside it:
 * the clock interrupt writes the 8-EIP ring every tick and the game bumps Beat every Present, and a 1 kHz reseal of H7RB's CRC (or a game write
 * racing the interrupt's reseal) is what the sealed block must never see. H7RB stays as Slice 1 made it (64 B, CRC, ordinal 448); it is written
 * only when a hang is handed to Slice 1's L1 recovery (WD_CAUSE_HANG, wd_rb_record_fault via WdHandoff).
 *
 * Pure functions on plain integers, so the kernel (core/clock.cpp, diagnostics/boot_marks.cpp), the game's dev / playtest heartbeat
 * (src/playtest/playtest.c) and the host test (tools/hosttest/watchdog_s2_test.go) compile the same code. No kernel types, no 64-bit arithmetic.
 *
 * Who writes what (one CPU, so a field written by one side only needs no lock):
 *   game    Beat (+1 per Present), Thread (its KTHREAD, fs:[0x28]), Stage; once per start, the clear of a latched record (WdHbTakePrevious)
 *   PC      Mode (xbx poke; persists across quick reboots)
 *   kernel  everything else, from the clock interrupt (WdHbTick) and at kernel entry (WdHbBootInit)
 * A latched record stays frozen (WD_HB_F_LATCHED: no ring writes, no second latch) until the game has copied it out and cleared it.
 * ------------------------------------------------------------------------------------------------------------------------------------------ */
#ifndef H720_WATCHDOG
#ifdef H720_PROBE1
#define H720_WATCHDOG H720_PROBE1 /* default on for -probe1 1 kernel builds; override explicitly with -DH720_WATCHDOG=0 */
#else
#define H720_WATCHDOG 0 /* non-probe1 / release builds stay byte-identical */
#endif
#endif

#define WD_HB_MAGIC 0x42483748u /* "H7HB" little-endian; written last at an initialisation */
#define WD_HB_VERSION 1u
#define WD_HB_ORDINAL 449u /* oxos_wd_hb (data export): PROPOSED, not yet in exports.txt; added with the pin of an H720_WATCHDOG=1 kernel */

#define WD_HB_STAGE_NONE 0u /* no heartbeat yet in this start */
#define WD_HB_STAGE_GAME 1u /* the last beat was a game / menu frame: the short limit */
#define WD_HB_STAGE_LOAD 2u /* the last beat was a loading-screen or Bink movie frame: the long limit */

#define WD_HB_F_ARMED 0x01u   /* a beat has been seen in this start: the ring records and the limit counts */
#define WD_HB_F_LATCHED 0x02u /* a hang was recorded: the block is frozen until the game takes it (WdHbTakePrevious) */
#define WD_HB_F_PAUSED 0x04u  /* the limit ran out while the beating thread was suspended (PauseTitle): the count restarted; a beat clears it */
#define WD_HB_F_DPC 0x08u     /* recovery ran from the DPC */
#define WD_HB_F_ISR 0x10u     /* recovery ran from the clock interrupt itself (the DPC did not run within WD_HB_DPC_GRACE_MS) */

#define WD_HB_MODE_RECOVER 0x01u /* Mode bit (PC poke): after the record, hand the hang to recovery (Slice 1's L1 handoff, else bug check WD_HB_BUGCHECK); 0 = record only (default) */

#define WD_HB_GAME_MS 4000u  /* #763: snappy 4 s gameplay/menu/Bink/GPU hang limit (fast enough testers never hit power) */
#define WD_HB_LOAD_MS 12000u /* #763: 12 s loading-screen hang limit (down from 30 s) */
#define WD_HB_DPC_GRACE_MS 500u /* a queued recovery DPC that has not run after 0.5 s: the clock interrupt runs the recovery */
#define WD_HB_BUGCHECK 0x44573748u /* "H7WD": the bug check code, and H7RB's code for a hang handed to L1 */

typedef struct wd_hb {
    wd_u32 magic;       /* 0x00 WD_HB_MAGIC */
    wd_u8 version;      /* 0x04 WD_HB_VERSION */
    wd_u8 cause;        /* 0x05 WD_CAUSE_NONE or WD_CAUSE_HANG (Slice 1's codes) */
    wd_u8 stage;        /* 0x06 WD_HB_STAGE_* (game) */
    wd_u8 flags;        /* 0x07 WD_HB_F_* (kernel) */
    wd_u8 mode;         /* 0x08 WD_HB_MODE_* (PC) */
    wd_u8 cursor;       /* 0x09 EIP samples written; the next goes to eip_ring[cursor & 7], the newest is eip_ring[(cursor - 1) & 7] */
    wd_u16 fails;       /* 0x0A hangs latched (saturates at 0xFFFF); Slice 3 clears it at a healthy settle */
    wd_u32 beat;        /* 0x0C game: +1 per Present */
    wd_u32 thread;      /* 0x10 game: the beating thread's KTHREAD (for the pause check) */
    wd_u32 seen_beat;   /* 0x14 kernel: beat at the last change it saw */
    wd_u32 beat_tick;   /* 0x18 kernel: the tick of that change (or of a pause restart) */
    wd_u32 hang_ms;     /* 0x1C kernel: how stale the beat was when the hang latched */
    wd_u32 eip_ring[8]; /* 0x20 kernel: the interrupted EIP of the last 8 ticks while armed */
} wd_hb_t;

typedef char wd_hb_size_check_[(sizeof(wd_hb_t) == 64u) ? 1 : -1];

/* Kernel entry (interrupts off). A cold start, or a block without the magic and version: zeros, then the magic last. A quick reboot keeps mode,
 * fails and a latched record (cause, hang_ms, cursor, the ring) for the next start's game to take; the old start's heartbeat goes. */
static inline void WdHbBootInit(volatile wd_hb_t *h)
{
    if (h->magic != WD_HB_MAGIC || h->version != WD_HB_VERSION) {
        volatile wd_u32 *w = (volatile wd_u32 *)h;
        int i;
        for (i = 0; i < 16; i++)
            w[i] = 0u;
        h->version = (wd_u8)WD_HB_VERSION;
        h->magic = WD_HB_MAGIC;
        return;
    }
    h->flags = (wd_u8)(h->flags & (WD_HB_F_LATCHED | WD_HB_F_DPC | WD_HB_F_ISR));
    h->stage = (wd_u8)WD_HB_STAGE_NONE;
    h->beat = 0u;
    h->thread = 0u;
    h->seen_beat = 0u;
    h->beat_tick = 0u;
}

/* Each clock tick (1 kHz, CLOCK_LEVEL, interrupts off). Now = the tick count, Eip = the interrupted EIP. Paused(Thread) says whether the beating
 * thread is suspended; it is asked only when the limit has run out, never per tick (null = never paused). Returns 1 on the tick that latches. */
static inline unsigned WdHbTick(volatile wd_hb_t *h, wd_u32 Now, wd_u32 Eip, int (*Paused)(wd_u32))
{
    wd_u8 f, c;
    wd_u32 beat, stale;
    if (h->magic != WD_HB_MAGIC)
        return 0u;
    f = h->flags;
    if (f & WD_HB_F_LATCHED)
        return 0u;
    beat = h->beat;
    if (beat != h->seen_beat) {
        h->seen_beat = beat;
        h->beat_tick = Now;
        f = (wd_u8)((f | WD_HB_F_ARMED) & ~WD_HB_F_PAUSED);
        h->flags = f;
    }
    if (!(f & WD_HB_F_ARMED))
        return 0u;
    c = h->cursor;
    h->eip_ring[c & 7u] = Eip;
    h->cursor = (wd_u8)(c + 1u);
    stale = Now - h->beat_tick;
    if (stale < (h->stage == WD_HB_STAGE_LOAD ? WD_HB_LOAD_MS : WD_HB_GAME_MS))
        return 0u;
    if (Paused && Paused(h->thread)) {
        h->beat_tick = Now;
        h->flags = (wd_u8)(f | WD_HB_F_PAUSED);
        return 0u;
    }
    h->hang_ms = stale;
    h->cause = (wd_u8)WD_CAUSE_HANG;
    if (h->fails != 0xFFFFu)
        h->fails = (wd_u16)(h->fails + 1u);
    h->flags = (wd_u8)(f | WD_HB_F_LATCHED);
    return 1u;
}

/* The ring oldest first (Out[0] the oldest, Out[7] the newest); a slot never written reads 0. */
static inline void WdHbRingOrdered(const volatile wd_hb_t *h, wd_u32 *Out)
{
    wd_u8 c = h->cursor;
    int i;
    for (i = 0; i < 8; i++)
        Out[i] = h->eip_ring[(c + i) & 7];
}

/* Game: one Present. Thread = fs:[0x28], Stage = WD_HB_STAGE_GAME or WD_HB_STAGE_LOAD.
 * Ordering avoids a false hang latch across stage changes on IRQ0:
 *   - LOAD -> GAME (tightening 30 s -> 10 s): bump beat BEFORE stage so an IRQ0 between the stores resets beat_tick under the old LOAD limit.
 *   - GAME -> LOAD or same stage: write stage BEFORE beat so an IRQ0 between the stores never sees a tighter limit with a stale beat_tick. */
static inline void WdHbBeat(volatile wd_hb_t *h, wd_u32 Thread, wd_u32 Stage)
{
    h->thread = Thread;
    if (h->stage == WD_HB_STAGE_LOAD && Stage == WD_HB_STAGE_GAME) {
        h->beat = h->beat + 1u;
        __asm__ volatile("" ::: "memory");
        h->stage = (wd_u8)Stage;
    } else {
        h->stage = (wd_u8)Stage;
        __asm__ volatile("" ::: "memory");
        h->beat = h->beat + 1u;
    }
}

/* Game, before its beat: a latched record is copied to Out (64 bytes) and the block unfrozen (cause and flags zero; fails, mode, hang_ms and the
 * ring stay). Returns 1 when there was one. While the block is latched the clock interrupt writes nothing, so the copy is whole. */
static inline unsigned WdHbTakePrevious(volatile wd_hb_t *h, wd_hb_t *Out)
{
    const volatile wd_u32 *s = (const volatile wd_u32 *)h;
    wd_u32 *d = (wd_u32 *)Out;
    int i;
    if (h->magic != WD_HB_MAGIC || !(h->flags & WD_HB_F_LATCHED))
        return 0u;
    for (i = 0; i < 16; i++)
        d[i] = s[i];
    h->cause = (wd_u8)WD_CAUSE_NONE;
    h->flags = 0u;
    return 1u;
}

/* #1476 Hole #1: arm H7HB immediately before CallTitleEntry() with WD_HB_STAGE_LOAD (12 s)
 * so early-boot hangs before the title's first Present/beat are caught. When ClearLatched != 0
 * (H7PK already persisted the previous hang), clears stale WD_HB_F_LATCHED so a prior hang
 * never leaves the next boot blind. */
static inline void WdHbArmEarly(volatile wd_hb_t *h, wd_u32 Now, wd_u32 Thread, int ClearLatched)
{
    if (!h || h->magic != WD_HB_MAGIC || h->version != WD_HB_VERSION)
        return;
    if (ClearLatched) {
        h->cause = (wd_u8)WD_CAUSE_NONE;
        h->flags = 0u;
    }
    if (h->flags & WD_HB_F_LATCHED)
        return;
    h->mode = (wd_u8)(h->mode | WD_HB_MODE_RECOVER);
    h->stage = (wd_u8)WD_HB_STAGE_LOAD;
    h->thread = Thread;
    h->seen_beat = h->beat;
    h->beat_tick = Now;
    h->flags = (wd_u8)((h->flags | WD_HB_F_ARMED) & ~WD_HB_F_PAUSED);
}

/* Return 1 when path names default.xbe (case-insensitive basename after '\', ';', or '/'). */
static inline int wd_path_is_default_xbe(const char *path)
{
    static const char def[] = "default.xbe";
    const char *base = path;
    const char *p;
    wd_u32 i;
    if (!path || !path[0])
        return 0;
    for (p = path; *p; p++) {
        if (*p == '\\' || *p == ';' || *p == '/')
            base = p + 1;
    }
    for (i = 0; def[i]; i++) {
        char c = base[i];
        if (c >= 'A' && c <= 'Z')
            c = (char)(c + ('a' - 'A'));
        if (c != def[i])
            return 0;
    }
    return base[i] == '\0';
}

/* #1476 Hole #2: prevent infinite crash-loops on a broken scratch XBE (e.g. h720dev\xbx\*.xbe).
 * Fall back directly to <game_folder>\default.xbe (preserving H7PK / CRASH.BIN) whenever a
 * non-default XBE failed during early boot (last_stage <= WD_STAGE_GAME_INIT) or hit
 * fails >= WD_RB_MAX_FAILS / WD_MODE_RECOVERY_SHELL. */
static inline int wd_should_fallback_default(const char *relaunch_path, const wd_rb_t *rb, wd_u32 last_stage)
{
    if (!relaunch_path || !relaunch_path[0] || !rb || !wd_rb_valid(rb))
        return 0;
    if (wd_path_is_default_xbe(relaunch_path))
        return 0;
    if (rb->fails == 0u)
        return 0;
    if (last_stage <= WD_STAGE_GAME_INIT)
        return 1;
    if (rb->fails >= (wd_u8)WD_RB_MAX_FAILS || rb->mode == (wd_u8)WD_MODE_RECOVERY_SHELL)
        return 1;
    return 0;
}

#endif /* H7_WD_RB_H */
