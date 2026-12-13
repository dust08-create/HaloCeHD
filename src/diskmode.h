/* diskmode.h - the rules of the DISK SPEED setting (#786, D-arch-271 / D-arch-279 / D-arch-282). Included by diskmode.c (the console) and compiled on the PC by
 * tools/h7/diskmode_test.go, which runs THIS file against a modelled drive. So it is pure: no kernel call, no global, no include; u8 and u32 come from the includer.
 * The drive and the disk are behind struct ud_io (the console's calls: IDENTIFY, SET FEATURES, the sample read, the kernel's error count); everything that decides is here.
 *
 * Mode numbers: a list index i from 0 to 4 is UDMA 2 + i (UDMA 2..6, the ones a player can pick); the indexes 5 and 6 are UDMA 1 and UDMA 0, which only show when the drive
 * is in one (a slow-disk test): never offered, never saved. UDMA 2 is the default every start begins at (our kernel sends it, D-arch-271).
 * What is offered (IDENTIFY): word 88 low byte = the supported UDMA modes (bit m = mode m), high byte = the selected one. Word 93 (cable) is a hint:
 * bits 15:14 = 01 make it valid, bit 13 = 1 an 80-wire cable; unknown (0, a SATA bridge) does not hide a mode, a clear 40-wire does.
 * Raising a mode is tested: the same sample is read at UDMA 2 and at the new mode and the two are compared (a difference gets one repeat of the pair); a read
 * error, a rise of the kernel's retry / ICRC count during the raised pass, or a difference goes back to UDMA 2. */
#ifndef DISKMODE_H
#define DISKMODE_H

#define UD_INL static inline __attribute__((always_inline))   /* the functions with one caller: no body of their own, no alignment gap */

#define UD_N          5u                /* the list indexes that can be set and saved: UDMA 2 .. 6 */
#define UD_LIST       7u                /* list entries: the above, then UDMA 1 and UDMA 0 (shown, never set) */
#define UD_HELP_N     10u               /* the row's help strings: one per list entry, then one per state below */
/* what the row says besides the value (the "fell" state is sticky until the next change) */
enum { UD_ST_OK = 0, UD_ST_UNAVAIL = 1, UD_ST_LOCK = 2, UD_ST_FELL = 3 };
/* ud_run: UD_R_OK the mode is in use; UD_R_NOTEST no sample could be read at UDMA 2 and the mode was not raised; UD_R_FELL the test failed and the drive is
 * back at UDMA 2 (or, when the drive does not confirm even that, asked to be: nothing more can be done from here) */
enum { UD_R_OK = 0, UD_R_NOTEST = 1, UD_R_FELL = 2 };

/* the sample: UD_PLACES places of UD_PLACE_BYTES each, spread over the partition from 16 MB (past the FAT) in steps of 64 MB: 448 MB at most, inside every partition of the
 * disk. Real file data lives there on a used disk; a place that is all zero proves nothing, so at least one place must hold data (ud_need: the kernel's counters show a
 * link error on any data, so one is enough). The partition is the one the game runs from (ud_part reads it from the running XBE's path). */
#define UD_PLACES      8u
#define UD_PLACE_BYTES 0x20000u
#define UD_QUICK       1u               /* the places of the liveness read of a proven mode at start: 128 KB */
UD_INL u32 ud_place(u32 k) { return 0x1000000u + k * 0x4000000u; }
UD_INL u32 ud_need(u32 np) { return np > 1u; }               /* the one-place liveness read needs no data (IDENTIFY and the counters decide) */

/* the kernel's counter block (our kernel's data export 446, H720Stats): u32 magic "H7B1" at +0, u32 size at +4, u32 CmdRetries at +0x34, u8 IcrcCount at +0x163 */
#define UD_STATS_MAGIC 0x31423748u
#define UD_STATS_SIZE  0x164u
UD_INL u32 ud_blk_ok(u32 magic, u32 size) { return magic == UD_STATS_MAGIC && size >= UD_STATS_SIZE; }
UD_INL u32 ud_cnt(const u8 *b)
{
    return *(const u32 *)(b + 0x34) + b[0x163];
}

/* the partition number (1..99) of a path that starts \Device\Harddisk0\Partition<k> (case-insensitive; the XBE's own path) and goes on with a backslash or ends; else 0 */
UD_INL u32 ud_part(const char *s, u32 n)
{
    static const char key[] = "\\device\\harddisk0\\partition";
    u32 i, k = 0;
    for (i = 0; i < 27u; i++) if (i >= n || ((u32)(u8)s[i] | 0x20u) != ((u32)(u8)key[i] | 0x20u)) return 0u;
    for (; i < n && s[i] >= '0' && s[i] <= '9'; i++) k = k * 10u + (u32)(s[i] - '0');
    return i > 27u && i < 30u && (i == n || s[i] == '\\') ? k : 0u;
}

/* the selected UDMA mode of IDENTIFY word 88 (high byte, the highest bit), -1 = none */
static int ud_selected(u32 w88)
{
    u32 h = w88 >> 8 & 0xFFu;
    return h ? 31 - __builtin_clz(h) : -1;
}

/* the list index of a selected mode: UDMA 2 to 6 are 0 to 4, UDMA 1 and 0 are 5 and 6 (shown as they are), none shows as UDMA 2 */
static u32 ud_index(int sel)
{
    return (u32)sel > 6u ? 0u : sel < 2 ? 6u - (u32)sel : (u32)sel - 2u;
}

/* the offered list indexes, bit i = index i (bit 2 + i of word 88): index 0 always; a higher one below top when word 88 lists it, unless word 93 says 40-wire or ctr = 0 */
static u32 ud_offer(u32 w88, u32 w93, u32 top, u32 ctr)
{
    if (!ctr || ((w93 & 0xC000u) == 0x4000u && !(w93 & 0x2000u))) return 1u;   /* ctr 0: the test could not see errors (no counter block, or no partition to read): nothing faster */
    return (w88 >> 2 & ((1u << top) - 1u)) | 1u;
}

/* the spinner: cur is where the player left it, prev what the row showed last (the list wraps, so a step of one down is cur + 1 = prev; anything else, the first look
 * (prev 0xFF) included, counts as up), offer the allowed indexes (the caller always allows the mode in use). The next allowed entry in the direction the player turned. */
static u32 ud_pick(u32 cur, u32 prev, u32 offer)
{
    u32 n, d = (cur + 1u) % UD_LIST == prev ? UD_LIST - 1u : 1u;    /* cur < UD_LIST: the engine's spinner position */
    for (n = UD_LIST; n && !(offer >> cur & 1u); n--) cur = (cur + d) % UD_LIST;
    return n ? cur : 0u;
}

/* the help string of the row: the value's own, or the state's when there is one to tell */
UD_INL u32 ud_help(u32 value, u32 state) { return state ? UD_LIST - 1u + state : value; }

/* ---- the sample hash: FNV-1a over the sample's dwords; *nz collects the dwords' OR (0 = the block holds no data). One changed dword always changes the hash (xor with
 * an odd multiplier is a bijection per step); two or more changes cancel with a chance of 2^-32 ---- */
#define UD_H0 0x811C9DC5u
static u32 ud_hash(u32 a, const u8 *p, u32 n, u32 *nz)
{
    u32 i, w;
    for (i = 0; i + 4u <= n; i += 4u) {
        w = (u32)p[i] | (u32)p[i + 1u] << 8 | (u32)p[i + 2u] << 16 | (u32)p[i + 3u] << 24;
        *nz |= w;
        a = (a ^ w) * 0x01000193u;
    }
    return a;
}


/* ---- the drive, as the logic sees it (one drive: the callbacks take no context) ---- */
struct ud_io {
    int (*set)(u32 idx);                        /* SET FEATURES, transfer mode UDMA 2 + idx, then IDENTIFY: the mode the drive now reports as selected, -1 = refused, or no answer */
    u32 (*read)(u32 *h, u32 np);                /* read the first np places of the sample and hash them into *h (set to UD_H0 first; ud_hash); 1 = all read and ud_need(np) of them held data */
    u32 (*errs)(void);                          /* the kernel's count of retried commands and interface CRC errors: it must not rise during the raised pass */
};

/* Put the drive on list index to (from = the index in use now); returns UD_R_*. Raising: UDMA 2 first when it is not there, a baseline read at UDMA 2, the new mode, the
 * drive must say it is selected, the same sample again, the two hashes must be equal and the kernel's error count must not move; a difference is tried once more (the disk
 * may have been written between the two passes). quick (the start, a mode already proven by a level load): no baseline, no compare, one place read at the new mode as a
 * liveness check. Any failure goes back to UDMA 2. Lowering to 0 is not tested. */
static u32 ud_run(const struct ud_io *io, u32 from, u32 to, u32 quick)
{
    u32 a, b, e, n, bad = 1;                                    /* bad: 0 passed, 1 failed, 2 the hashes differ (try again) */
    if (to == from || to >= UD_N) return UD_R_OK;
    for (n = 0; to && n < 2u; n++) {                            /* (a lowering skips the loop: untested, UDMA 2 must be confirmed) */
        a = b = UD_H0; bad = 0;
        if (!quick) {
            if ((n || from) && io->set(0) != 2) bad = 1;        /* the drive is up (from, or the first pass of a repeat): UDMA 2 for the baseline */
            else if (!io->read(&a, UD_PLACES)) {
                if (!n && !from) return UD_R_NOTEST;
                bad = 1;
            }
        }
        if (!bad) {
            if (io->set(to) != (int)(2u + to)) bad = 1;
            else {
                e = io->errs();
                if (!io->read(&b, quick ? UD_QUICK : UD_PLACES) || io->errs() != e) bad = 1;
                else if (!quick && a != b) bad = 2;
            }
        }
        if (bad != 2) break;
    }
    if (!bad) return UD_R_OK;
    return io->set(0) == 2 && !to ? UD_R_OK : UD_R_FELL;        /* any failure: UDMA 2 (a lowering is its own request: only the confirmation is checked) */
}

/* ---- what a start and a menu change do to the saved setting (saved = ini disk_speed, try = ini disk_try) ----
 * try is 1 from the save that follows a raised mode until the first level loaded at that mode (diskmode.c ud_loaded): a start that finds it still 1 did not
 * get that far, and goes back to UDMA 2. The mark is written with the menu's own save and cleared by one write at the first level load: a start with the mode
 * proven writes nothing. */
#define UD_NONE       0xFFu             /* ud_plan.apply: nothing to put on the drive */
struct ud_plan { u8 apply, saved, try, fell, dirty; };      /* apply = the list index to put on the drive (0 = lower to UDMA 2) or UD_NONE */

/* menu = 1: the player chose list index choice. menu = 0 (the start): the saved mode is the target, UDMA 2 when try is still 1 or the drive does not list it, and the drive
 * (it may still be raised from an earlier run: a quick restart keeps it) is put on the target when it is not there. inuse = the list index the drive reports. */
static void ud_plan(struct ud_plan *p, u32 menu, u32 choice, u32 saved, u32 try, u32 inuse, u32 ours, u32 ok, u32 offer)
{
    u32 t;
    p->apply = UD_NONE; p->saved = (u8)saved; p->try = (u8)try; p->fell = UD_ST_OK; p->dirty = 0;
    if (!ok || !ours) return;                                   /* nothing is read, nothing is changed: the setting belongs to the kernel that runs */
    if (menu) {
        if (choice != inuse && (offer >> choice & 1u)) p->apply = (u8)choice;
        return;
    }
    t = saved;                                                  /* a list value, 0..6 (the ini is clamped to the list); only what offer has is a mode */
    if (try) { if (t) p->fell = UD_ST_FELL; p->saved = 0; p->try = 0; p->dirty = 1; t = 0; }
    else if (!(offer >> t & 1u)) { p->fell = UD_ST_UNAVAIL; t = 0; }   /* this drive does not list it: the ini keeps the choice, the drive goes to UDMA 2 */
    if (t || inuse) p->apply = (u8)t;
}

/* the result of ud_run applied to the plan; menu = 1 for a menu change, 0 for the start's apply */
static void ud_settle(struct ud_plan *p, u32 r, u32 want, u32 menu)
{
    if (r == UD_R_OK) {
        if (menu) { p->saved = (u8)want; p->try = want ? 1u : 0u; p->dirty = 1; }
        return;
    }
    if (r == UD_R_NOTEST) { p->fell = UD_ST_UNAVAIL; return; }
    p->saved = 0; p->try = 0; p->fell = UD_ST_FELL; p->dirty = 1;
}

#endif
